# Kav for Android

A small app (no libraries, ~30 KB) around the phone call screen:

- **The call screen** — the same page as in the browser (a WebView on the PC's Kav server), paired once.
- **"Hey Kav" with the app closed or the screen off** — a foreground service streams your speech to the PC, which
  listens for the wake word (only speech is sent while Kav is idle). Kav's answers play on the phone.
- **Real notifications** — Kav's replies, reminders (also location reminders), security alerts, and approval
  requests with **Allow / Deny** buttons; "find my phone" rings the alarm sound.
- **Location in the background**, for location reminders.
- **Offline mode inside the app** — the phone's own speech recognition and voice (the WebView has neither).

The PC takes one phone connection at a time: while the app is open the page talks to the PC, when it's closed the
service does. Listening in the background costs battery; switch it off in ☰ → This phone, or with the
notification's **Stop listening**. Android may stop background apps: ☰ → This phone → "Don't let Android stop Kav".

## Install

On the phone, open Kav in the browser (the QR code from the tray → **Connect phone…**), then ☰ → **Install the Kav
app** (downloads `Kav.apk` from your PC; Android asks to allow installing from the browser), then ☰ → **Open in the
Kav app** to pair it.

## Build (on the PC)

Needs the Android SDK (Android Studio) and a JDK 17–21 (Gradle 8.13 doesn't run on newer Java):

```powershell
cd android
$env:JAVA_HOME = "<a JDK 17-21>"
.\gradlew.bat assembleRelease
```

The PC's Kav server hands out `app/build/outputs/apk/release/app-release.apk` at `/kav.apk`. The release build is
signed with the local debug key, which is fine for installing it yourself.
