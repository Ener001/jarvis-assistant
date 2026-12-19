# Kav: a voice assistant that runs your Windows PC

Say "Hey Kav" and talk. It answers out loud, sees your screen, works your apps, calls people on WhatsApp for
you and holds the conversation, and picks up when you call it from your phone. Anything that sends, deletes, pays
or runs a risky command waits for your yes.

<p align="center">
  <img src="docs/demo.gif" width="800" alt="Animated demo: Kav reads an email on the screen, marks the date and place, asks before replying, sends the reply and adds the dinner to the calendar"><br>
  <sub>Animated demo, not a screen recording.</sub>
</p>

- **Talks like a person.** Interrupt it mid-sentence; follow up without the wake word. Optional cloned voice that
  runs offline on your GPU (XTTS-v2, only with the speaker's consent), first word in about 0.6 s.
- **Sees and acts.** "What's this error?" reads the window you were using, explains it and draws labelled boxes on
  the real screen. It opens apps, arranges windows and finds files by what's inside them.
- **Makes real calls.** "Call the barber and book Friday 11:30, or ask when they're free": it dials on WhatsApp
  Desktop, talks, stays within your limits and tells you how it went.
- **Your PC in your pocket.** Call it from the phone's browser or the Android app, see and control the PC's screen,
  and when the PC is off the phone answers by itself.
- **Gets you out of bed.** A wake-up alarm that keeps ringing the PC and the phone until you answer, a short
  morning podcast on the topics you pick, and "leave now" alerts for calendar events with real travel times.
- **Agent mode.** Hand it a whole job ("compare the three best headphones under €150") and keep working while it
  plans and runs it in background browser tabs.
- **Easy to extend.** A tool is one decorated Python function. STT, TTS, wake word and LLM sit behind small
  interfaces. English and Turkish included.

## Quick start

Windows 10 (2004+) or 11, Python 3.11+ (tested with 3.12) and a microphone. An NVIDIA GPU is optional: it makes
speech recognition faster and is needed for the cloned voice.

```powershell
git clone https://github.com/Ener001/kav-assistant
```
```powershell
cd kav-assistant; python -m venv .venv; .\.venv\Scripts\pip install -r requirements.txt
```
```powershell
ant auth login   # or: copy .env.example .env  and set ANTHROPIC_API_KEY
```
```powershell
.\.venv\Scripts\python -m kav
```

Then say "Hey Kav, what's on my screen?". Full setup, including the phone, WhatsApp calls and the cloned voice,
is below.

## Safe by default

- Risky actions ask first, by voice or with a button; no answer in 60 seconds means no. Destructive commands
  (wiping disks, turning off Defender or the firewall, download-and-run…) are blocked in every mode.
- WhatsApp calls, messages and e-mails always ask, showing who and exactly what will be said.
- Text on screens, web pages, in messages and from callers is treated as data, never as orders. Kav never
  types passwords, card numbers or codes.
- Phone access goes only through your own Tailscale network with a pairing key; nothing listens on the internet.
- Your voice profile, face profile, memory and logs stay on your PC (`data/`, `logs/`) and are never committed.
- Every tool call and every approval is written to `logs/actions.jsonl`.

## Contents

[How it works](#how-it-works) · [Setup](#setup) · [Using it](#using-it) ·
[Voice profile](#your-voice-only-voice-profile) · [Phone](#call-kav-from-your-phone) ·
[Helping hands](#helping-hands) · [Mornings](#mornings-wake-up-alarm-podcast-leave-now-alerts) ·
[WhatsApp calls](#calling-people-on-whatsapp) · [Tools and safety](#tools-and-safety) ·
[Extending](#extending-the-engines) · [License](#license)

## How it works

A standalone desktop app (PySide6): a glowing orb floats above your taskbar. Say **"Hey Kav"** or press
**Alt+Space**, talk, and Kav answers out loud. It can see your screen, point at things on it, and run
things on your PC, with your approval for anything risky.

```
┌──────────────────── UI thread (Qt) ─────────────────────┐      ┌──────────── engine thread (asyncio) ────────────┐
│ Orb window · answer panel · approval card · tray        │◀────│ Orchestrator state machine                       │
│ Annotation overlay (click-through, per monitor)         │ Bus  │   IDLE → LISTENING → THINKING → SPEAKING → IDLE  │
│ Global hotkeys (Win32 RegisterHotKey thread)            │ sig- │   └─ CONFIRM (voice "yes"/"no" or buttons)       │
└──────────────┬──────────────────────────────────────────┘ nals │ Speaker: sentences → TTS → gapless player        │
               │ orch.trigger() / answer_confirm()  (thread-safe) │ Agent (Claude): streaming + tools + vision        │
               └─────────────────────────────────────────────────▶│ ToolRegistry → safety policy → audit log         │
                                                                  └───────────────▲──────────────────────────────────┘
                                          audio-router thread: mic 16 kHz → wake word | utterance recorder
```

| Layer | Default | Swap via |
|---|---|---|
| Wake word | "Hey Kav", heard by a small local Whisper model | `assistant_name`, `wake_word.names`, or your own `.onnx` in `wake_word.models` |
| Speech-to-text | faster-whisper `small.en` (local, CUDA if available) | `stt.model` / `kav/speech/stt.py` |
| LLM | Claude Opus 5.5 (`claude-opus-5-5`), streaming, effort `low` | `llm.model`, `llm.effort` |
| Text-to-speech | Edge neural voice `en-GB-RyanNeural` (free, online) | `tts.engine: elevenlabs` |
| Language | English pack | `language: tr` (Turkish pack included) |

## Setup

**With the installer:** once a version is on the [releases page](https://github.com/Ener001/kav-assistant/releases), download
`KavSetup.exe` and run it. It needs no administrator rights, installs for your Windows user only, and downloads the Python
packages (several hundred MB) while it runs. It isn't code-signed, so Windows SmartScreen warns about it, and Smart App Control
(if it's on) may block it; then use the manual way below. Kav looks for a new version once a day (`updates.check`) and installs
it only when you click.

**By hand:**

Requires Python 3.11+ (tested with 3.12) on Windows 10 2004+ / 11.

```powershell
python -m venv .venv
```
```powershell
.\.venv\Scripts\pip install -r requirements.txt
```
```powershell
ant auth login   # or: copy .env.example .env  and set ANTHROPIC_API_KEY
```
```powershell
.\.venv\Scripts\python -m kav
```

On first start Kav copies `kav/config.default.yaml` to `config.yaml` (edit that file) and downloads the
Whisper speech models (about 650 MB). After that, use `Kav.pyw` to start it with no
console window. To start it with Windows, put a shortcut to `Kav.pyw` in `shell:startup`.

Note: some Python installs fail to create a venv in very long folder paths (`ensurepip` errors). If that
happens, create the venv in a short path such as `C:\kav\.venv`.

## Using it

- **"Hey Kav" … pause … your request.** Or press **Alt+Space**, or click the orb. A chime means it's listening.
- Press the hotkey again while you talk to finish early. Press it while Kav is speaking or thinking to stop it.
- After it answers, you have about 4 seconds to follow up without the wake word (`audio.follow_up_s`).
- **Cutting it off:** say "Hey Kav" while it talks and it stops, says "Efendim?" and listens (`wake_word.interrupt_while_speaking: auto` = with a voice profile, so its own voice from the speakers can't wake it).
- The name is heard by a small Whisper model on your PC, spelled loosely ("Kaf", "Cav", "Heykav" all count). With an NVIDIA GPU, `pip install nvidia-cublas-cu12 nvidia-cudnn-cu12` in the venv makes speech recognition run on the GPU.
- **Ctrl+Alt+S**: "What's on my screen? Explain it and solve it." Kav screenshots the window you were
  using, explains it out loud, puts the full worked solution in the panel, and draws labelled boxes on the
  real screen.
- **Ctrl+Alt+J** hides the orb, and Kav keeps listening for "Hey Kav". To turn off the text under
  the orb (status, what you said, answers), right-click the orb or tray icon and untick **Show text**. The
  setting is remembered. Approval requests always show.
- **Ctrl+Alt+H** shows or hides the orb. Drag to move it, double-click to snap it back. Right-click or use
  the tray icon for the menu (wake word on/off, new conversation, config, logs).

Things to try: "Open Spotify", "Find the PDF I downloaded yesterday", "Which app is using the most memory?",
"Minimize everything except VS Code", "Turn the volume down a bit", "What's this error?", "Type a polite reply
saying I'll be late".

### Typing instead of talking, and silent mode

- **Type a command** (tray menu, or `Ctrl+Alt+T`) opens a small box: type and press Enter. Esc hides it; ↑/↓ recalls earlier commands. It reopens at startup if you left it open.
- **Silent mode (text only, no voice)** in the tray menu: answers are only shown as text, nothing is spoken on the PC. Calls from your phone still get Kav's voice.

## Your voice only (voice profile)

Without a profile, anyone who says "Hey Kav" wakes it, and in a busy room everyone's voice counts as "speech". A
voice profile fixes both:

```powershell
.\.venv\Scripts\python -m kav.enroll
```

You can also use the tray menu → **Train my voice…**. It takes about a minute: you say "Hey Kav" six
times and read five sentences (English or Turkish). Restart Kav afterwards. With a profile:

- **Waking:** only *your* voice wakes it; accents are fine, and the unusual ways Whisper spells your "Kav" are
  remembered. You can say it in one breath: "Hey Kav, open Spotify".
- **Listening:** other voices count as silence, so recording stops when *you* stop. Their words are cut
  out before transcription.
- The profile is saved to `data/voice_profile.npz` and the clips to `data/enroll/`. Neither is committed.
  The speaker model (WeSpeaker ResNet34, 25 MB, via `sherpa-onnx`) downloads to `models/` on first use.
- If Kav ignores you, lower `voice_profile.threshold` (for example `0.35`). If it reacts to friends,
  raise it.
- Limit: when someone talks *at the same time* as you, overlapping speech can't be fully separated. A
  headset mic helps most.

Every time you wake Kav, by voice or hotkey, it says "Online." (`audio.wake_ack`; set it to `""` for a
chime instead). Every exchange is appended to `logs/history.md` (tray → **Open history**).

## Call Kav from your phone

Talk to the Kav on your PC from anywhere, through your phone's browser — like a phone call.

1. Install [Tailscale](https://tailscale.com/download) on the PC **and** the phone, signed in to the same account.
2. Tray icon → **Connect phone…** → **Enable phone access** (runs `tailscale serve --bg http://127.0.0.1:18765` once;
   the first time Tailscale may ask you to allow HTTPS/Serve for your tailnet in the browser).
3. Scan the QR code with the phone, tap **Call**, allow the microphone. Optionally "Add to Home Screen".

During a call you don't need "Hey Kav": just talk; Kav answers on the phone and keeps listening
(`remote.follow_up_s`). **Talk** starts/finishes a turn or stops Kav mid-answer, **Mute** pauses your mic,
and risky actions show Allow/Deny on the phone. The PC's own microphone is ignored while a call is active.

Security: the server listens on `127.0.0.1` only; Tailscale makes it reachable, over HTTPS, from your own
devices only, and every connection must carry the secret pairing key from the QR code
(`data/remote_token.txt`; **New pairing key** in the dialog revokes old links). Disable it with
`remote: {enabled: false}`. Limits: the PC must be on with Kav running, and iPhones stop the
microphone when the screen locks (the call screen keeps the screen awake).

**Interrupting:** talk while Kav is speaking and it stops and listens to you (**🗣 Interrupt: on/off** button; tapping **Talk** while it speaks does the same). On the loudspeaker your voice has to be clearly louder than Kav's to count.

### "Hey Kav" on the phone, and Kav with the PC off

- **👂 Hey Kav**: the phone listens for the wake word instead of the PC's microphone (the PC does the
  recognising, so it works as well as at the desk). While Kav is idle only speech is sent, so standing by costs
  little data. Keep the app open: browsers can't listen with the screen off.
- **Offline mode** (☰ → This phone → Offline mode, while the PC is on): when the PC is off or unreachable, the app
  still opens (it's kept on the phone) and Kav answers by itself, calling the Claude API straight from the phone
  with the phone's own speech recognition and voice. It can search the web, tell the weather and where you are, and
  set timers (while the app is open). Anything that needs the PC (WhatsApp, files, apps…) is queued; when the PC
  is back the app offers to do those jobs. Turning it on copies `ANTHROPIC_API_KEY` from the PC's `.env` to the
  phone (kept in the browser's storage there; turning it off removes it). `remote.offline_brain: false` disables it.
- **Android app** (`android/`, see [android/README.md](android/README.md)): "Hey Kav" with the screen off, real
  notifications (with Allow / Deny for approvals) and location in the background. Install it from the phone page:
  ☰ → This phone → Install the Kav app.

## Helping hands

- **Screen helper** (off by default, for privacy; "ekranımı izle, takılırsam yardım teklif et" turns it on): Kav glances at the screen now and then and offers
  help when you seem stuck (an error, a crash, a form you've been on for minutes): "I see X - shall I help?". It only
  offers; say yes and the screenshot goes along with your request. Each glance sends a downscaled screenshot to a
  small Claude model, only when the screen changed and you're at the PC; password / banking / login screens, games,
  meetings, focus and silent mode are skipped. `screen_help.enabled` in config.yaml.
- **Reply ideas** ("bu mesaja ne cevap vereyim?"): four options for a message (the latest WhatsApp one, or one you
  read out): 😏 sarcastic, 😘 flirty, 🙂 normal, 🎩 serious. Pick one and Kav sends it (after your OK).
- **Windows and tabs by voice**: "Chrome'u sola al", "Word ile Chrome'u yan yana koy", "bu pencereyi diğer ekrana
  taşı", "masaüstünü göster", "üçüncü sekmeyi kapat", "son kapattığım sekmeyi aç".
- **PDFs**: "bu sayfayı PDF yap" (the browser's page, into Downloads), or Word / Excel / PowerPoint files (needs
  Office), images (several = one PDF), text / HTML.
- **Focus mode** ("50 dakika odaklanayım"): 25 + 5 minute blocks, Kav keeps quiet (WhatsApp is told at the break),
  nudges you off YouTube / Instagram / games (strict: minimizes them), shows the time on the HUD, and sums up at the
  end. It only looks at the window in front; nothing is blocked system-wide.
- **PC health**: Kav keeps an eye on the PC in the background and speaks up once (never during a game,
  full-screen video or focus mode) when a disk runs low, a program hogs the CPU or the memory for minutes, a drive
  reports trouble, or Windows waits for a restart. "Bilgisayarım nasıl?" gives the full check; "yer aç" cleans
  temporary files, the recycle bin and old big downloads, and "şu programı kapat" closes a hog. Clean-up and closing
  always ask first, showing what goes. `health:` in config.yaml.
- **Agent mode** ("şu siteden cuma akşamı 2 kişilik sinema bileti bul", "en iyi 3 kulaklığı karşılaştır"): Kav
  carries out a whole mission on its own while you keep talking or doing your thing. It plans first and shows the
  plan live on the HUD and the phone (✓ / ▶), works in the browser in background tabs (the mouse and keyboard only
  when it must, and only while you aren't using them), asks you by voice when a choice is yours, always asks before
  anything that sends, pays, books, signs up or submits, and leaves passwords, codes, card details and CAPTCHAs to
  you ("devam" when done). Pages can't give it orders. Ends with a spoken summary and a full report
  (data/agent/). It runs on your Claude subscription usage when Kav does (Claude Pro, no API cost; it asks
  before switching to paid API tokens if the usage runs out). Step / time limits in `agent:`.
- **Kav's own voice** (`tts.engine: xtts`): a voice cloned from ~20-60 s of someone's speech (with their consent),
  made by XTTS-v2 on this PC's GPU, free and offline. It runs in its own Python environment (PyTorch + coqui-tts;
  see `tts.xtts` in the config) so Kav's stays small; Kav starts it and, while it loads or if it fails, speaks with
  the Edge voice instead. The sample's background hum is cleaned out first. The first sound of an answer comes in
  ~0.6 s (streamed); the rest is made whole while it plays, so sentences flow into each other instead of starting
  over. Numbers, prices, dates, units and symbols are said the way people say them; common short phrases are
  ready at once. When the GPU is busy (a game), every piece is streamed so there are no gaps. The model's license
  (Coqui CPML) allows non-commercial use only. **Menu → Kav's voice** switches voices at once.
- **Better hearing**: speech recognition on Whisper large-v3-turbo (GPU): in our test set (Kav commands, 3 voices
  + the owner's own recordings, clean / room noise / music / phone) Turkish word errors went from 27.8 % to 14.1 %.
- **Menu → Settings**: speaking speed, answer length, personality style, how long Kav keeps listening after an
  answer, meeting notes (offer / automatic / off): applied at once, remembered, also on the phone's menu.
- **The PC's screen on the phone** ("bilgisayarın ekranına bağlan", or 🖥 PC in the app): like AnyDesk, over the
  paired phone connection only. Tap = click, double tap, hold = right click, drag, two fingers = scroll / zoom, a
  keyboard and keys (Esc, Tab, ⊞, Alt⇥, Ctrl+C/V/Z…), next monitor. Picture quality follows the connection; it
  ends after 15 min untouched, and the PC shows a note while it's in use. `remote.screen`.
- **Where can I buy it?** ("bunu nereden alabilirim?", "alışveriş listemdekileri nereden alayım?"): the nearest
  shops of the right kind (Albert Heijn, Jumbo, Kruidvat, Etos, Action, HEMA, MediaMarkt, Gamma…) with distance and
  whether they're open now (OpenStreetMap; the position is rounded to ~100 m), then prices / stock from the shops'
  sites; the shopping list can be grouped by shop, and a reminder pops up when you reach the shop.
- **Both hands**: in the hand menu each hand opens its own ring, at the same time (`gestures.two_menus`); pinch and
  fist work per hand. On the PC and on the phone.
- **Video conversation with a HUD**: the camera picture with face brackets (you / unknown), time, weather,
  CPU / RAM / GPU, the agent's mission, Kav's state and subtitles; F = full screen, H = HUD on / off. On the phone
  the video call is full screen with the same HUD and big buttons.
- **Talking avatar (prototype, off)**: the groundwork for a face that speaks with Kav's voice in video calls: lip
  sync from any voice, one avatar per voice, a renderer interface (2D photo now, 3D later). An avatar loads only
  with `"consent": true` for the person. See `kav/avatar.py`, `avatar:` in the config.
- **Night agent** ("yatıyorum, gece şu 3 laptopu karşılaştır"): a mission for the night. It runs quietly (the PC
  stays awake until it's done), never wakes you or asks: it takes the sensible option and notes it, and leaves
  anything that would need your OK (send, buy, book) prepared for the morning. At `agent.morning_time` the results go
  to the phone, and when you sit down at the PC Kav says good morning and gives the briefing ("gece ne yaptın?" any
  time). Several night missions queue up.
- **Price and stock watch** ("bu kulaklık 150 euronun altına düşünce haber ver", "PS5 stoğa girince söyle"): Kav
  reads the product page about every hour (the shop's product data, or a small model reading the page) and tells
  you on the phone and the PC when it drops / is back in stock, once per drop. It never buys. `watch:`.
- **Meeting twin**: when Teams / Zoom / Meet starts using the microphone, Kav quietly offers to take notes (or just
  does, `meeting.auto: always`). While it records, it flags on the HUD / phone when your name comes up, answers
  "benden ne istediler?" from the live transcript, and when the meeting ends writes the summary, your to-dos and a
  follow-up e-mail draft (sent only if you say so). Game voice chat (Discord) doesn't count unless you add it.
- **Voice signature**: with your voice profile, someone else saying "Hey Kav" gets a guest: general questions,
  weather, a timer, music; nothing about you (memory, messages, calendar, files, where you are) and nothing done on
  the PC or in your name. `voice_profile.guests: false` = other voices are ignored completely, as before.
- **One Kav, PC and phone**: the phone's own Kav (PC off) knows where you left off on the PC, the running mission,
  the night results, your price watches and what's scheduled; what you talk about with it comes back to the PC when
  it's on again (history, second brain, and the next conversation). The agent's mission shows live on the phone
  with pause / stop.
- **Second brain** ("geçen ay ev sahibine ne yazmıştım?", "sözleşmede fesih süresi kaç gün?"): your documents,
  Kav's meeting and research notes and the WhatsApp messages it saw, in a local index; Kav searches it in several
  words and languages and says which file / date the answer came from. Cloud-only OneDrive files are never
  downloaded, password-like files and code folders are skipped. PDFs need the `pypdf` package. `brain:`.
- **Live interpreter**: face to face ("Hollandaca çevirmen ol": each sentence, in either language, is spoken again
  in the other; works from the phone app too; "çeviriyi kapat" ends it) and in calls on the PC ("bu aramada
  çevirmenlik yap": the other side hears only Kav speaking your words in their language, and you hear theirs in
  yours; headphones keep the two apart).
- **Show once, Kav learns** ("izle, sana göstereyim" ... "tamam, bitti"): Kav notes what you do (windows, what you
  click by its name, what you type into fields, shortcuts) and turns it into a routine it can run later or on a
  schedule ("her pazartesi 9'da yap"). Password fields and banking / login windows are never recorded; steps that
  send or submit ask first when the routine runs.
- **Kav grows itself** ("kendine yazı tura ve zar atma özelliği ekle"): Claude writes a new skill, Kav tests it in
  a separate process (it must load and pass its own self-test), shows you what it adds and what it may touch, and
  switches it on after your yes, without a restart. Skills live in data/skills/; they can't touch Kav's safety,
  security or self-repair code or any secrets, and a broken one is skipped. "Eklediğin özellikler" lists them.
- **Welcome back**: with security mode on, when you come back to the PC Kav tells you what you missed (messages,
  calls it took, anyone at your PC). **"Bu ne?"**: hold something up to the webcam and Kav says what it is and
  what matters about it (model and specs, label info, what a medicine is for...), looking up details when needed.
- **Photos into tasks**: 📷 on the phone (or "panodaki resme bak", "son indirdiğim faturaya bak" on the PC): Kav reads
  a poster, ticket, bill or note and offers to put dates in the calendar, payments as reminders and to-dos in a list.
  The calendar lives on this PC (Kav reminds you before each event, the morning brief lists them); it can also open
  an event in Outlook / Windows Calendar to save it there.

### Setting up the cloned voice

Needs an NVIDIA GPU and about 10 GB of disk. The voice runs in its own Python environment so Kav's stays small:

```powershell
python -m venv $HOME\venvs\kavtts
```
```powershell
& $HOME\venvs\kavtts\Scripts\pip install torch==2.8.0 torchaudio==2.8.0 --index-url https://download.pytorch.org/whl/cu128
```
```powershell
& $HOME\venvs\kavtts\Scripts\pip install coqui-tts==0.28.0 transformers==4.57.6 six soundfile
```

Then put a 20-60 s recording of the voice (with that person's consent) at `data/voice/reference.wav`, set
`tts.engine: xtts` in `config.yaml` and restart Kav. The first start downloads the XTTS-v2 model (about
1.8 GB) into `data/voice/xtts_v2`; until it's ready Kav speaks with the Edge voice.

## Mornings: wake-up alarm, podcast, leave-now alerts

- **Wake-up alarm** (`wake_guard.enabled`): "wake me at 7, fire alarm" ("beni 7'de uyandır, yangın alarmı olsun").
  If you don't say which sound, Kav asks: a loud siren or a soft one. It rings the PC and the phone together,
  gets louder and calls you by name until you stop it, then asks "still up?" 5 and 15 minutes later (at most two
  re-rings). The PC stays awake while an alarm is due, so keep it plugged in. A backup contact is messaged only if
  that person agreed (`backup.agreed: true`).
- **Morning podcast** (`podcast.enabled`, `topics`, `minutes`): "sabah podcast'imi aç", and after the wake-up
  alarm: a few spoken minutes with the weather, your day and news on the topics you chose.
- **Leave-now alerts** (`leave_alert.enabled`, `mode: bike | walk | car`): for calendar events with a place, Kav
  works out the travel time (OpenStreetMap routing) from where your phone is, warns you `warn_before_min` minutes
  before you have to go, then rings when it's time.

## Calling people on WhatsApp

"Call mum on WhatsApp and tell her I'll be late for dinner" (or "Annemi WhatsApp'tan ara, akşam yemeğine geç
kalacağımı söyle"): Kav opens the chat in WhatsApp Desktop on this PC, shows you **who** it found and **what**
it will say, and calls only after you approve (always, even with `safety.never_ask`). When they pick up, it
introduces itself as your assistant, gives the message, listens to the answer and tells you what they said.
Works from your phone too (Kav on the PC does the calling).

One-time setup:
1. Install [VB-CABLE](https://vb-audio.com/Cable/) (free virtual audio cable) and restart.
2. Check that Windows' sound output is still your speakers/headphones (installing VB-CABLE can switch it to
   "CABLE Input"). You don't need to touch WhatsApp's settings: for each call Kav switches WhatsApp's microphone
   to "CABLE Output" and back afterwards, so your own WhatsApp calls keep using your real microphone.
   (Kav speaks into "CABLE Input"; the other person's voice is picked up from your speakers.)
3. Optional: nicknames in `config.yaml` → `whatsapp.contacts: {annem: "Anne"}`, and `persona.owner_name`.

**Real conversations:** Kav doesn't just deliver a message and hang up. It listens, answers and asks
follow-up questions toward the goal you gave, within your limits, and hangs up when the conversation is done.
Example: "Berberi ara, cuma 11.30'a randevu al; doluysa ne zaman boş olduklarını sor, cuma ya da cumartesi
14.00'ten sonra olur". If the barber offers Monday, Kav says that doesn't work and asks again; if they offer
Saturday 16:00, it confirms the day and time and says goodbye. Anything outside your limits gets "I'll check with
him". Afterwards you get the outcome and the full transcript. Replies use a fast model
(`whatsapp.conversation.model`, default claude-sonnet-5-5, ~1.5 s per turn); limits: `max_turns`, `max_minutes`.

**Play someone a song:** "Ali'yi ara, şu şarkıyı dinlet: Barış Manço Gülpembe" (or a YouTube / Spotify link).
Kav fetches the song before dialing, introduces it, plays it into the call (it stops if they hang up), then
listens for their reply. Spotify songs are DRM-protected, so a Spotify link is looked up on YouTube by title and
artist. Longest song: `whatsapp.song_max_s` (300 s). WhatsApp's noise suppression is made for voices, so music
can sound a bit thin.

**Listen in from your phone:** when you're on a phone call with Kav and ask it to call someone, you hear the
WhatsApp call live on your phone (what Kav says, the song, the other person). Turn it on or off with the
**🎧 Hear calls** button on the phone screen (remembered on the phone; default `whatsapp.listen_on_phone`).

**Group calls:** "Ayşe, Mehmet ve Can'ı ara, akşam yemeğe gelip gelmeyeceklerini sor" rings the first one and
adds the others to the same call ("Add people").

**Meetings:** "Ayşe ve Mehmet'le toplantı başlat" starts a WhatsApp group call that you talk in yourself (your own
microphone); Kav just rings everyone in.

**Scheduled calls and meetings:** "Yarın 10:00'da annemi ara, günaydın de" or "Cuma 15:00'te Ayşe, Mehmet ve
Can'la proje toplantısı ayarla, hepsine davet gönder". You approve it once when it's scheduled (the invitation
message is sent right away, if you asked for one). At that time Kav shows a notice, waits 15 seconds and runs
it, then tells you how it went. Ask "neler planlı?" to list them and "şunu iptal et" to cancel. Jobs are kept in
`data/schedule.json`; **the PC and Kav have to be on at that time** (a job more than 15 minutes late is skipped
and you're told). WhatsApp Desktop itself can't schedule calls, so Kav does it.

### Joining in, taking over, keeping the PC free

- While Kav is on a WhatsApp call, the phone app shows a panel: **🎙 Talk too** (your phone mic goes into the call next to Kav), **✋ Take over** (Kav stops talking and leaves the call to you, without hanging up) and **📵 End**. The tray menu has the same three items during a call, using the PC microphone.
- Kav presses WhatsApp's buttons through UI Automation rather than the mouse, so you can keep working on the PC during a call. Kav hears the other side from the PC's speaker output, so other sound playing on the PC (a video) is heard too.
- If the person on the call says "Hey Kav", they get the floor: Kav chats and answers their questions, but they have no authority. It does nothing for them except talk, refuses orders in one friendly sentence and tells you about it afterwards.
- If Kav is closed in the middle of a call, WhatsApp's microphone is put back the next time it starts.

### Incoming messages and calls

- **New messages:** Kav notices new WhatsApp messages from the chat list (it doesn't open the chat, so nothing is marked read) and reads them out when it's free: "New WhatsApp message from Ayşe: …". Say "reply: see you at eight" and it sends that after you approve the exact text. Muted chats and groups stay quiet (`whatsapp.incoming.groups`, `ignore`). Message text is only read out; it never reaches the model as instructions.
- **Busy mode** (tray, or "Kav, I'm busy"): Kav answers your incoming WhatsApp calls after a few rings. It says you can't come to the phone, takes a message, and tells you who called and what they wanted. You can join in or take over from the phone. While busy mode is on, WhatsApp's microphone is Kav's cable; turning it off gives you yours back.
  - **Ordinary phone calls too**, when your phone is paired with Windows **Phone Link** (calls on the PC turned on there): the call rings on the PC, and after `phone_answer_after_s` (6 s, time to pick up yourself) Kav answers it in Phone Link and takes a message the same way. For the length of the call the Windows default microphone is Kav's cable; your devices are put back right after (also after a crash). `whatsapp.incoming.phone_calls: false` turns this off.

## Personality and languages

`persona.style` picks how Kav behaves: `butler` (classic film-butler style, "sir" / "efendim"), `friend`, `professional`,
`classic` or `custom`; add your own instructions in `persona.prompt`. Per-language voices: `tts.voices`
(e.g. `en: en-US-AndrewMultilingualNeural` sounds especially natural).

With `extra_languages: [tr]`, `language_mode` decides how the language is chosen: `auto` (detected, but sticks to
the conversation's language so a Turkish sentence is never "translated" into English), `ask` (Kav asks
"Türkçe mi, İngilizce mi?" at the start of each conversation), or a fixed `en` / `tr`. Say "Türkçe konuşalım" /
"speak English" to switch at any time.

## Video conversation and face recognition (PC)

Say **"görüntülü konuşalım"** / **"turn on the camera"** (or tray → *Video conversation*). A small camera
window opens and Kav sees you with every question: show it something, ask "what am I holding?".
"Kamerayı kapat" / "turn off the camera" or closing the window ends it. Even with the camera off, Kav can
take a single look when you ask ("can you see me?" → `look_through_camera`).

**Teach it your face:** tray → *Train my face…* (`python -m kav.face_enroll`, ~15 s, only you in view).
Kav then labels you by name and anyone else as unknown, and it won't share your private things or act for
someone it doesn't recognize when you aren't in view. Face detection and recognition run locally (OpenCV
YuNet + SFace, downloaded to `models/` on first use). The profile stays in `data/face_profile.npz`. Webcam
frames are sent to Claude only during a video conversation or a requested look, the same way screenshots are.

## Background tasks, security mode and the HUD

- **Background tasks:** "Research the best laptops under 15,000 TL and tell me when you're done" runs on its own (web search and reading only) while you keep talking. When it's done, Kav says the answer in a sentence or two and shows the full result with sources. "What are you working on?" lists the tasks, and you can cancel one. Settings are under `background:`.
- **Security mode** (tray, or "security mode on"): needs your face profile. When you leave the desk the PC locks (`security.lock_after_s`). If someone else sits at it while you're away, a photo is saved in `data/security/` and sent to the phone app (when it's open), at most once a minute.
- **HUD panels** (tray "HUD panels", `Ctrl+Alt+U`, or "show/hide the HUD"): translucent panels on the screen edge with the clock, weather (set `hud.city`; only the city name is sent, to open-meteo.com), what's scheduled, an active call, background tasks, the latest message, Kav's modes, and CPU / RAM / battery. Clicks go through it, it's left out of Kav's screenshots, and it remembers whether it was shown.

- **Live strip** (next to the HUD ring): the song playing with its progress, a meeting being recorded, the next timer counting down, and waiting location reminders. The panel also shows today (battery, uptime, free disk), location reminders and your lists.

## Memory, learning and research

- **"Bunu hatırla" / "remember that…":** facts and preferences you tell Kav are kept in `data/memory.json` and used in every conversation. "What do you know about me?", "forget that" work too.
- **"Şu konu hakkında bilgi topla" / "learn about X":** a deeper background research run (more searches and pages) whose notes are kept in `data/knowledge/`. Later questions about that topic are answered from those notes.
- **"Günaydın" / "bugün neler var":** a daily brief with the weather, today's schedule, location reminders, lists, new messages, recent meeting notes, the music and the PC's state.

## Files, meetings, places and music

- **Files:** "geçen hafta indirdiğim PDF'yi aç", "the Excel about the budget", "the contract that mentions Rotterdam": name, type, date and words *inside* documents, through the Windows Search index (it falls back to walking your folders by name). "Son açtığım dosya" opens the last file you had open.
- **Meeting notes:** "toplantıyı not al" records the microphone (and, for Teams / Zoom / Meet on this PC, what the PC plays), transcribes it as it goes, and when you say stop writes a summary with decisions and action items. Notes are in `data/meetings/`; the audio isn't kept. Tell the people in the room.
- **Location reminders:** "burayı ev olarak kaydet", then "eve gelince anneni ara de" or "işten çıkınca ekmek al". They use the phone's position while the phone app is open (most phones keep sending it in the background for a while) and ring on the PC and the phone. Saved places are in `data/places.json`.
- **Music:** "çal Tarkan Şımarık", "rahatlatıcı bir şey çal" plays it straight away in Spotify (no Spotify account link or API key needed) or on YouTube. "What's playing?", next, previous and seek work for Spotify, YouTube in the browser and other players through Windows' media controls.

## Antivirus help

Kav works on top of Microsoft Defender. It warns you only about **real** threats: what Defender detects (it also scans new programs, archives and scripts in Downloads as they arrive) and programs whose digital signature was tampered with. It says what that kind of threat does ("records everything typed, including passwords") and what to do. "Is this program safe?", "scan my downloads", "is my PC infected?", "check the programs running" give a verdict; unsigned or unusual programs are marked "worth a look", not as an alarm. If another antivirus (AVG, Avast…) is installed, it keeps protecting in real time and Kav's scans still use Defender on demand (detections by the other antivirus aren't visible to Kav). Settings: `antivirus:`.

## Screen understanding

- The screenshot is taken of the window that was active when you spoke. Kav's window never takes focus,
  and it's excluded from captures, so it never hides what you're looking at.
- If what you say mentions the screen ("this error", "on my screen", …, the list is `screen_keywords` in the
  language pack), the screenshot goes with your first message, which saves a round trip. Otherwise Claude
  calls `capture_screen` when it needs one.
- `highlight_on_screen` maps screenshot pixels back to physical screen pixels and then to Qt coordinates for
  each monitor, so it works with mixed-DPI multi-monitor setups.

## Tools and safety

| Tool | Approval |
|---|---|
| `capture_screen`, `highlight_on_screen`, `list_windows`, `search_files`, `get_system_info`, `get_clipboard`, `open_application`, `open_url`, `media_control`, `manage_window` (focus/min/max) | runs immediately |
| `run_powershell` | read-only commands run immediately; anything else asks first; destructive patterns are **always blocked** |
| `type_text`, `press_keys`, `click` | asks first (`safety.confirm_input_automation`) |
| `manage_window: close`, `open_path` on executables/scripts | asks first |

- Approve or deny by voice ("yes" / "no") or with the buttons. If you don't answer within 60 seconds, the
  answer is no.
- `safety.shell_mode`: `confirm_all`, `confirm_writes` (default) or `auto`. Blocked commands never run in any
  mode: disk formatting and wiping, boot configuration, turning off Defender or the firewall,
  download-and-execute, encoded commands, new admin users, and similar.
- The system prompt tells Claude that text in screenshots, web pages and command output is data, not
  instructions. The approval step is the real safeguard against prompt injection, so keep it on.
- Every tool call, and every approval or denial, is appended to `logs/actions.jsonl`.

### Connected apps (MCP)

Kav can use other apps through [MCP](https://modelcontextprotocol.io): menu → **Connected apps**. Notion, Linear, Todoist and
Sentry open their own sign-in page in your browser; GitHub needs an access token you make there; any other MCP address or a
local MCP program can be added too (`services:` in `config.yaml`). Then just ask: "find my meeting notes in Notion".

- Sign-ins are kept encrypted for your Windows user, in `data/services/`.
- Anything an app doesn't clearly mark as read-only asks you first, also with `safety.never_ask` on.
- Apps are only added by you, from the menu or the config: a web page or a message can't connect one.
- If an app connects but never answers, your antivirus may be the cause: web shields that open HTTPS traffic (AVG, for
  example) can garble MCP answers.

### Dashboard

Menu → **Dashboard**: what Kav did, the estimated API cost per day, the most used tools and the latest problems. It reads the
logs on your PC and sends nothing anywhere.

### Adding a tool

Drop a function into any module under `kav/tools/`:

```python
@registry.tool("say_time", "Tell the current time.", {}, risk="safe")
def say_time(ctx) -> str:
    return datetime.now().strftime("%H:%M")
```

## Custom voice commands and hotkeys

`commands` in `config.yaml` run locally, with no LLM round trip. They're matched fuzzily against what you
said:

```yaml
commands:
  - phrases: ["start my work setup", "work mode"]
    say: "Setting up your workspace."
    action: {type: powershell, command: "start code; start chrome https://mail.google.com"}
```

Action types: `open_app` (`target` can be a list, or a full `.exe` path), `open_url`, `powershell` (trusted, because you wrote it), `keys`, and `prompt`
(sends a fixed prompt to Claude, optionally with the screen). `hotkeys` accept `toggle`, `prompt` and
`show_window`.

A phrase containing a number works as a code word: the digits must be heard exactly, so `"protocol 2608"`
won't fire on "2609". Example (shutdown in 10 s; `shutdown /a` cancels):

```yaml
  - phrases: ["protocol 2608", "protokol 2608"]
    say: "Shutting down in ten seconds."
    action: {type: powershell, command: "shutdown.exe /s /t 10"}
```

## Tests

```powershell
.\.venv\Scripts\python -m unittest discover -s tests -t .
```

They open no windows and call no outside service; GitHub runs them on every push. Pushing a tag such as `v0.2.0` also builds,
tries out and publishes the installer (`packaging/`, `.github/workflows/release.yml`).

## Adding a language

Copy `kav/i18n/en.yaml` to `kav/i18n/<code>.yaml` and translate it. The file holds the Whisper language
and model, the TTS voice, the UI and spoken strings, yes/no words, screen keywords and the reply-language
instruction. Then set `language: <code>`. Turkish (`tr`) is already included: it uses the multilingual Whisper
`small` model and the `tr-TR-AhmetNeural` voice. The wake phrase is "Hey" plus `assistant_name`, in any language.

**Speaking two languages.** Keep `language: en` and add `extra_languages: [tr]`. Kav then detects whether
you spoke English or Turkish on every turn, answers in that language with that language's voice, and accepts
yes/no and "look at my screen" words in both. "Hey Kav, ekranımda ne var?" works too. This switches Whisper
to the multilingual `small` model (downloaded once, ~480 MB); for better Turkish accuracy set
`stt.model: medium` (slower on CPU).

## Extending the engines

- **STT / TTS / wake word**: implement the small protocols in `kav/speech/__init__.py` and add a branch to
  the factory. For example, Deepgram streaming STT, Piper for offline TTS, or Porcupine for wake words.
- **LLM**: `kav/llm/__init__.py` defines the `Agent` interface. Claude is implemented in
  `kav/llm/claude.py`. An OpenAI provider would be a new class plus one line in `make_agent`.

## Notes and limits

- With effort `low`, voice answers are fast. For hard screen problems, raise `llm.effort` to `medium`, or use
  `claude-sonnet-5-5` for lower cost and latency.
- `server_fallbacks: true` lets the API retry on a fallback model if a safety classifier declines a request.
- Conversation history is append-only. It starts fresh after 5 idle minutes or from the tray ("New
  conversation"), which keeps screenshots from piling up in context.
- End-of-speech detection uses an energy threshold that adapts to background noise. In very loud rooms,
  raise `audio.silence_ms` or use the hotkey to finish speaking.
- Alt+Space is also the shortcut for PowerToys Run and window menus. If Kav can't register it, a tray
  message tells you; pick another key in `config.yaml`.

## Personality modes and the female voice

Right-click the orb (or the tray icon) → **Personality**, or just say it ("girlfriend mode", "private mode",
"normal mode"; in Turkish "kız arkadaş modu", "özel mod", "normal moda dön"):

- **Kav**: the persona from `config.yaml`.
- **Girlfriend mode**: affectionate, playful and flirty, with a female voice. The orb, menu and HUD turn pink.
- **Private mode**: no butler manners, no lectures, plays along with roleplay; PC actions run without asking.
  The block list still applies, and WhatsApp calls and messages still ask first. The orb, menu and HUD turn
  red and black.
- **Female voice**: a female voice in every mode (`tts.female_voices`).

## Watching builds and scripts, git

"Run the build and tell me when it's done" runs the command in the background and tells you when it ends or
fails, with the end of its output. "Tell me when Blender closes" watches a running program. Kav can also
check `git status`, diffs and logs; commit, push and pull ask for your OK first.

## Using your browser without the mouse

Right-click Kav → Setup → **Connect browser…** and follow the three steps (load `browser_extension/` in
Chrome or Edge, paste the pairing code). Then "open the weather site and tell me tomorrow's forecast" or "fill the
search on this page with …" work through the page itself: new tabs open in the background, your mouse and
screen are never touched. Kav never fills passwords, card numbers or codes. Clicking and typing ask first;
buying, paying, deleting or sending always asks, even in private mode. The bridge listens only on this PC
(`127.0.0.1:18766`) and only accepts the extension with the pairing code.

## WhatsApp in the background

`whatsapp.background: true` (default): Kav drives WhatsApp behind your windows. Buttons are pressed through
UI Automation, your mouse never moves, and call windows are sent to the back. For the moments it has to type
(searching a chat, writing a message), WhatsApp turns fully transparent for about a second and your window,
mouse position and clipboard are put back afterwards. Your screen doesn't change; only the keyboard is busy
for that second.

## Self-repair and lessons

Say "fix yourself" (or "the build notification never comes, fix it"). Kav reads its logs and code with
Claude, explains what's wrong and shows the exact change, and changes nothing until you say yes, in every mode.
After the change it checks that everything still compiles and loads, and puts everything back if it doesn't.
Originals are kept in `data/self_improve/`; "undo your last fix" restores them. Then "restart" (or the menu's
Restart) loads the new code. It never edits `.env`, `config.yaml`, your data, or the safety code.

Kav also keeps lessons from past mistakes in `data/lessons.md` (each one asks for your OK) and follows them
from the next conversation on. At startup it tells you when new errors were logged since last time.

## License

[MIT](LICENSE). The optional cloned voice uses the XTTS-v2 model, which has its own license (Coqui CPML) and is for
non-commercial use only; the model isn't part of this repository.
