"use strict";
// Kav phone call screen. Talks to kav/remote/server.py over one WebSocket:
//   phone -> PC: binary int16 16 kHz frames (mic), JSON {type: call_start|call_end|talk|stop|text|confirm}
//   PC -> phone: binary int16 24 kHz PCM (speech), JSON events (state, transcript, response, ...)

const $ = (id) => document.getElementById(id);
const PALETTE = {           // same colours as the desktop orb (kav/ui/orb.py)
  offline:   ["#3a3f4d", "#5b6275", 0.02, 0.2],
  loading:   ["#6b7a99", "#a6b3d1", 0.025, 0.4],
  idle:      ["#3a6df0", "#23d5ff", 0.035, 0.25],
  listening: ["#00e5ff", "#2bffb8", 0.060, 0.6],
  thinking:  ["#8a5cff", "#ff4fd8", 0.080, 2.2],
  speaking:  ["#4d8bff", "#b8f2ff", 0.050, 0.8],
  confirm:   ["#ffb02e", "#ff6a3d", 0.060, 0.9],
  error:     ["#ff3b5c", "#ff8a3d", 0.050, 0.5],
};
const LABEL = { idle: "Ready", listening: "Listening", thinking: "Thinking", speaking: "Speaking",
                confirm: "Waiting for your OK", loading: "Starting up", offline: "Offline", error: "Problem" };

// ---------------------------------------------------------------- pairing token
let token = null;
const m = location.hash.match(/token=([A-Za-z0-9_\-]+)/);
for (const k of ["token", "speaker", "listen", "barge"]) {      // keep a phone paired under the app's first name
  const v = localStorage.getItem("jarvis_" + k);
  if (v !== null && localStorage.getItem("kav_" + k) === null) localStorage.setItem("kav_" + k, v);
}
if (m) { localStorage.setItem("kav_token", m[1]); history.replaceState(null, "", location.pathname); }
token = localStorage.getItem("kav_token");

// ---------------------------------------------------------------- state
let ws = null, connected = false, inCall = false, muted = false, state = "offline";
let ctx = null, micStream = null, micNode = null, micAnalyser = null, outGain = null, outAnalyser = null;
let nextTime = 0, sources = [], wakeLock = null, retry = 1000;
// Loudspeaker mode (default): the phone's echo canceller is off, because on Android it switches audio
// to "call mode" and plays Kav through the quiet earpiece. Echo is avoided instead by not sending
// the mic while Kav's voice is playing. Off = earpiece + echo cancelling (hold it like a phone call).
let speaker = localStorage.getItem("kav_speaker") !== "0";
// "Hear calls": when Kav calls someone on WhatsApp, the call (what Kav says, the song, their voice)
// is streamed here too. null = use the PC's default (config: whatsapp.listen_on_phone)
let listen = localStorage.getItem("kav_listen");
const echoTail = 0.35;   // seconds after playback ends before the mic counts again
// "Interrupt": talking while Kav speaks stops it and it listens to you (barge-in). On by default.
let barge = localStorage.getItem("kav_barge") !== "0";
// A WhatsApp call Kav placed (PC tells us): you can talk in it too, take it over, or end it.
let wa = { active: false, name: "", talk: false, source: "", takeover: false };
let pre = [], loudRun = 0;
// "Hey Kav" standby: the mic goes to the PC, which waits for the wake word. While Kav is idle only speech is
// sent (with half a second before it and 1.6 s after), so standing by costs little data.
let standby = false, sbNoise = 0.003, sbHang = 0, sbPre = [];
// Offline: the PC doesn't answer, so the phone answers by itself (offline.js), if that was set up.
let offline = false;
const OFF = window.KavOffline;
// How much of Kav's own voice comes back into the mic (mic level / playback level), learned while it speaks.
// It changes with the room, the volume and the camera (Android switches to a more sensitive mic when the camera
// is on), so a fixed ratio took the echo for you talking and cut Kav off.
let leak = 0, playStart = 0, loudHist = [];
function frameRms(buf) {
  const a = new Int16Array(buf); let s = 0;
  for (let i = 0; i < a.length; i++) s += a[i] * a[i];
  return Math.sqrt(s / Math.max(1, a.length)) / 32768;
}

function toast(text, ms = 3000) {
  const t = $("toast"); t.textContent = text; t.style.display = "block";
  clearTimeout(toast._t); toast._t = setTimeout(() => (t.style.display = "none"), ms);
}

function setState(s) {
  state = PALETTE[s] ? s : "idle";
  $("state").textContent = LABEL[state] || state;
}

function updateButtons() {
  $("conn").className = connected ? "on" : (offline ? "solo" : "");
  $("conn").querySelector("span").textContent = connected ? (inCall ? (standby ? "waiting for “Hey Kav”" : "in call") : "connected")
    : (offline ? "PC off · Kav on the phone" : "offline");
  $("menuBtn").disabled = false;
  const offWake = offline && wakeSolo;
  $("sb").disabled = !connected && !(offline && OFF.canListen());
  $("sb").classList.toggle("on", (connected && inCall && standby) || offWake);
  $("sb").textContent = ((connected && inCall && standby) || offWake) ? "👂 Hey Kav: on" : "👂 Hey Kav";
  showDeferred();
  if (offline) {                                 // the PC is off: Kav on the phone
    $("call").disabled = false; $("call").textContent = "🎙 Talk"; $("call").classList.remove("hang");
    for (const id of ["talk", "text", "send"]) $(id).disabled = false;
    $("photo").disabled = true;
    $("mute").disabled = true; $("vid").disabled = $("hands").disabled = true;
    return;
  }
  $("vid").disabled = $("hands").disabled = !connected;
  $("pcscreen").disabled = !connected;
  $("vid").classList.toggle("on", camVideo); $("hands").classList.toggle("on", camHands);
  $("vid").textContent = camVideo ? "📹 Video: on" : "📹 Video call";
  $("hands").textContent = camHands ? "✋ Hand menu: on" : "✋ Hand menu";
  $("call").disabled = !connected;
  $("call").textContent = inCall && !standby ? "Hang up" : "Call";
  $("call").classList.toggle("hang", inCall && !standby);
  for (const id of ["talk", "mute"]) $(id).disabled = !inCall;
  for (const id of ["text", "send"]) $(id).disabled = !connected;
  $("photo").disabled = !connected;
  $("spk").textContent = speaker ? "🔊 Speaker" : "📞 Earpiece";
  const hear = listen !== "0";
  $("listen").textContent = hear ? "🎧 Hear calls: on" : "🎧 Hear calls: off";
  $("listen").classList.toggle("off", !hear);
  $("mute").classList.toggle("on", muted);
  $("barge").textContent = barge ? "🗣 Interrupt: on" : "🗣 Interrupt: off";
  $("barge").classList.toggle("off", !barge);
  $("wa").style.display = wa.active ? "block" : "none";
  $("waName").textContent = wa.name || "";
  const mine = wa.talk && wa.source === "phone";
  $("waTalk").textContent = mine ? "🎙 Talking (tap to stop)" : (wa.talk ? "🎙 Talking from PC" : "🎙 Talk too");
  $("waTalk").classList.toggle("on", mine);
  // while you talk in the call, the call's sound on this phone is turned down so it doesn't echo back in
  if (outGain) outGain.gain.value = mine ? (speaker ? 0.3 : 0.6) : 1;
  $("waTake").disabled = wa.takeover;
  $("waTake").textContent = wa.takeover ? "✋ It's your call" : "✋ Take over";
  $("mute").textContent = muted ? "Unmute" : "Mute";
}

// ---------------------------------------------------------------- websocket
function connect() {
  if (!token) { $("pair").style.display = "block"; return; }
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  ws = new WebSocket(`${proto}//${location.host}/ws?token=${encodeURIComponent(token)}`);
  ws.binaryType = "arraybuffer";
  ws.onopen = () => {
    connected = true; retry = 1000;
    if (offline) { offline = false; OFF.sleep(); setState("idle"); toast("The PC is back — Kav runs on the PC again"); }
    updateButtons();
    if (OFF.configured()) send({ type: "offline_sync" });   // what Kav knows about you, for the next time
    const talked = OFF.offlineLog ? OFF.offlineLog() : [];
    if (talked.length) { send({ type: "offline_history", items: talked }); OFF.clearLog(); }   // one memory
    if (localStorage.getItem("kav_standby") === "1" && !inCall && ctx && ctx.state === "running") startCall(true);
    if (listen !== null) send({ type: "listen_calls", on: listen !== "0" });
    if (camStream) sendCamState();                 // reconnected while the camera is on
    startLocation();
  };
  ws.onmessage = (e) => {
    if (typeof e.data === "string") {
      const ev = JSON.parse(e.data);
      if (window.KavVcall && KavVcall.onEvent(ev)) return;             // the video call's HUD numbers
      if (!window.KavScreen || !KavScreen.onEvent(ev)) onEvent(ev);
    }
    else if (window.KavScreen && KavScreen.isFrame(e.data)) KavScreen.frame(e.data);   // the PC's screen
    else playPcm(e.data);
  };
  ws.onclose = (e) => {
    if (window.KavScreen) KavScreen.close(false);
    const wasCall = inCall;
    connected = false; ws = null;
    const keep = standby;
    if (inCall) endCall(false);
    if (keep) localStorage.setItem("kav_standby", "1");     // listen again once the PC is back
    if (OFF.configured() && !offline) {                       // the PC doesn't answer: Kav on the phone
      offline = true; setState("idle");
      if (localStorage.getItem("kav_wake_solo") === "1") wakeSolo = OFF.wake(true);
    } else if (!offline) setState("offline");
    updateButtons();
    if (wasCall) toast("Call dropped — reconnecting…");
    setTimeout(connect, retry); retry = Math.min(retry * 2, 15000);
  };
}

function send(obj) { if (ws && ws.readyState === 1) ws.send(JSON.stringify(obj)); }

// ---------------------------------------------------------------- location (for "where am I", nearby, weather)
let locWatch = null, lastLoc = null;
function sendLocation(pos, force) {
  const c = pos.coords, now = Date.now();
  const moved = lastLoc ? Math.hypot((c.latitude - lastLoc.lat) * 111000,
                                     (c.longitude - lastLoc.lon) * 111000 * Math.cos(c.latitude * Math.PI / 180)) : 1e9;
  if (!force && lastLoc && now - lastLoc.t < 60000 && moved < 50) return;   // at most once a minute unless moved
  lastLoc = { lat: c.latitude, lon: c.longitude, t: now };
  send({ type: "location", lat: c.latitude, lon: c.longitude, acc: Math.round(c.accuracy || 0) });
}
function startLocation() {
  if (!("geolocation" in navigator) || locWatch !== null) return;
  locWatch = navigator.geolocation.watchPosition((p) => sendLocation(p, false), () => {},
                                                 { enableHighAccuracy: true, maximumAge: 60000, timeout: 30000 });
}
// "find my phone": loud beeps and vibration until the screen is tapped (max 45 s)
let ringing = null, stopRing = null;
function ringPhone(alarm) {
  if (ringing) return;
  const ctx = new (window.AudioContext || window.webkitAudioContext)();
  ctx.resume && ctx.resume();
  const end = Date.now() + 45000;
  const stop = (tapped) => { if (!ringing) return; clearInterval(ringing); ringing = null; stopRing = null; ctx.close();
                       document.removeEventListener("pointerdown", onTap, true);
                       if (navigator.vibrate) navigator.vibrate(0);
                       if (alarm && tapped) send({ type: "ring_ack" }); };    // a wake-up alarm: stop it on the PC too
  const onTap = () => stop(true);
  stopRing = () => stop(false);
  const beep = () => {
    if (Date.now() > end) return stop(false);
    [0, 0.25, 0.5].forEach((t, i) => {
      const o = ctx.createOscillator(), g = ctx.createGain();
      o.type = "square"; o.frequency.value = i === 1 ? 1568 : 1046;
      g.gain.setValueAtTime(0.6, ctx.currentTime + t); g.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + t + 0.2);
      o.connect(g); g.connect(ctx.destination); o.start(ctx.currentTime + t); o.stop(ctx.currentTime + t + 0.22);
    });
    if (navigator.vibrate) navigator.vibrate([300, 150, 300]);
  };
  beep(); ringing = setInterval(beep, 1200);
  document.addEventListener("pointerdown", onTap, true);
  toast(alarm ? "⏰ Alarm — tap to stop" : "Kav is ringing your phone — tap to stop", 8000);
}
// a location reminder: two chimes, a buzz, a long toast and a system notification if allowed
function remindPhone(text) {
  try {
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    [[880, 0], [1175, 0.22]].forEach(([f, t]) => {
      const o = ctx.createOscillator(), g = ctx.createGain();
      o.frequency.value = f; g.gain.setValueAtTime(0.5, ctx.currentTime + t);
      g.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + t + 0.4);
      o.connect(g); g.connect(ctx.destination); o.start(ctx.currentTime + t); o.stop(ctx.currentTime + t + 0.45);
    });
    setTimeout(() => ctx.close(), 1500);
  } catch (e) {}
  if (navigator.vibrate) navigator.vibrate([200, 100, 200, 100, 400]);
  toast(`📍 ${text}`, 12000);
  try {
    if ("Notification" in window && Notification.permission === "granted")
      new Notification("Kav", { body: text });     // desktop browsers; phones without a service worker skip it
  } catch (e) {}
}
function locateNow() {
  if (!("geolocation" in navigator)) return;
  navigator.geolocation.getCurrentPosition((p) => sendLocation(p, true), () => {},
                                           { enableHighAccuracy: true, maximumAge: 15000, timeout: 8000 });
}

// ---------------------------------------------------------------- the agent's mission, live (same as the PC's HUD)
function showMission(ev) {
  const box = $("mission");
  const over = ["done", "failed", "stopped"].includes(ev.status);
  box.style.display = "block";
  $("missionGoal").textContent = (ev.night ? "🌙 " : "🤖 ") + (ev.goal || "");
  const list = $("missionRows"); list.textContent = "";
  for (const r of ev.rows || []) { const d = document.createElement("div"); d.textContent = r; list.appendChild(d); }
  $("missionState").textContent = ev.status || "";
  $("missionPause").textContent = ev.status === "paused" ? "▶ Devam" : "⏸ Duraklat";
  $("missionPause").style.display = over ? "none" : "";
  $("missionStop").style.display = over ? "none" : "";
  if (over) setTimeout(() => { box.style.display = "none"; }, 60000);
}
$("missionPause").onclick = () => send({ type: "mission_ctl", action: $("missionPause").textContent.includes("Devam") ? "resume" : "pause" });
$("missionStop").onclick = () => { if (confirm("Görevi durdurayım mı?")) send({ type: "mission_ctl", action: "stop" }); };
$("missionHide").onclick = () => { $("mission").style.display = "none"; };

function onEvent(ev) {
  switch (ev.type) {
    case "locate": locateNow(); break;
    case "offline_config":
      if (OFF.setConfig(ev) && ev.key) toast("Offline mode is ready: Kav answers on the phone when the PC is off", 5000);
      if ($("sheet").classList.contains("open")) renderMenu(lastMenu);
      break;
    case "offline_error": toast(ev.text, 6000); break;
    case "menu": renderMenu(ev); break;
    case "gesture_items": gItems = ev.items || []; break;
    case "gesture":
      gState = (ev.menus || [ev]).some((m) => m.open || m.arming > 0) ? ev : null;   // both hands: ev.menus
      if (["open", "enter", "back", "slider"].includes(ev.event)) growRing(); else drawRing();
      if (ev.picked) toast(`✋ ${ev.picked}`);
      break;
    case "video": if (!ev.on && camVideo) setCamera(false, camHands); break;
    case "ring": ringPhone(!!ev.alarm); break;
    case "ring_stop": if (stopRing) stopRing(); break;
    case "hello": $("name").textContent = ev.name || "Kav"; document.title = ev.name || "Kav";
      if (ev.name) localStorage.setItem("kav_name", ev.name); setState(ev.state); break;
    case "state": setState(ev.value); break;
    case "transcript": $("you").textContent = !ev.text ? "" : ev.text.length > 170 ? `“${ev.text.slice(0, 170)}…”` : `“${ev.text}”`; break;
    case "response": $("answer").innerHTML = markdown(ev.text || ""); $("log").scrollTop = 1e9; break;
    case "status": $("status").textContent = ev.text || ""; break;
    case "confirm_request": $("confirmText").textContent = ev.text; $("confirm").style.display = "block"; break;
    case "confirm_done": $("confirm").style.display = "none"; break;
    case "notify": toast(`${ev.title}: ${ev.text}`, 4000); break;
    case "mission": showMission(ev); break;
    case "reminder": remindPhone(ev.text); break;
    case "stop_audio": stopPlayback(); break;
    case "security_alert": {
      toast(`🚨 ${ev.text}`, 8000);
      if (navigator.vibrate) navigator.vibrate([300, 150, 300]);
      const box = document.createElement("div");
      box.className = "alert";
      const cap = document.createElement("div"); cap.textContent = `🚨 ${ev.text}`;
      box.append(cap);
      if (ev.image) { const img = document.createElement("img"); img.src = ev.image; img.alt = "security photo"; box.append(img); }
      $("log").prepend(box); $("log").scrollTop = 0;
      break;
    }
    case "wa_call":
      if (ev.active && !wa.active) toast(`Kav is calling ${ev.name} — you can join in or take over below`, 5000);
      if (ev.talk && ev.source === "phone" && !(wa.talk && wa.source === "phone") && speaker)
        toast("You're in the call. Headphones or the earpiece (📞) avoid an echo.", 4000);
      wa = ev; updateButtons(); break;
    case "listen_calls":
      listen = ev.on ? "1" : "0"; updateButtons();
      if (ev.changed) toast(ev.on ? "You'll hear Kav's WhatsApp calls here" : "WhatsApp calls won't play here");
      break;
  }
}

// ---------------------------------------------------------------- call
async function startCall(sb = false) {
  if (inCall) {                                   // switch between a call and standby
    standby = sb; localStorage.setItem("kav_standby", sb ? "1" : "0");
    send({ type: "call_start", standby: sb }); updateButtons(); return;
  }
  try {
    ctx = ctx || new (window.AudioContext || window.webkitAudioContext)({ latencyHint: "interactive" });
    await ctx.resume();
    micStream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: !speaker, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
    });
    await ctx.audioWorklet.addModule("/static/worklet.js");
    const src = ctx.createMediaStreamSource(micStream);
    micAnalyser = ctx.createAnalyser(); micAnalyser.fftSize = 512;
    micNode = new AudioWorkletNode(ctx, "downsampler");
    micNode.port.onmessage = (e) => {
      if (!inCall || muted || !ws || ws.readyState !== 1) return;
      const relay = wa.active && wa.talk && wa.source === "phone";   // our mic goes into the WhatsApp call
      if (relay) { pre = []; ws.send(e.data); return; }               // talking in the call: always send (playback is turned down)
      if (standby && state === "idle" && ctx.currentTime >= nextTime + echoTail) {
        const v = frameRms(e.data), loud = v > Math.max(sbNoise * 3, 0.008);
        if (loud) { for (const f of sbPre) ws.send(f); sbPre = []; sbHang = 20; ws.send(e.data); return; }
        sbNoise = Math.min(0.02, sbNoise * 0.97 + v * 0.03);
        if (sbHang > 0) { sbHang--; ws.send(e.data); return; }
        sbPre.push(e.data); if (sbPre.length > 6) sbPre.shift();
        return;
      }
      if (ctx.currentTime < nextTime + echoTail) {                    // something is playing on this phone
        // only a voice clearly louder than the playback's echo counts as you talking
        const v = frameRms(e.data), echo = rms(outAnalyser);
        if (echo > 0.004) {                                           // learn the echo (not your voice: that's much louder)
          const r = v / echo;
          if (!leak) leak = r; else if (r < leak * 2) leak = leak * 0.9 + r * 0.1;
        }
        const settling = ctx.currentTime - playStart < 0.7;          // the echo jumps when playback starts
        const need = Math.max(speaker ? 0.05 : 0.02, echo * Math.max(speaker ? 1.4 : 0.6, leak * 1.3));
        loudHist.push(!settling && v > need); if (loudHist.length > 7) loudHist.shift();
        loudRun = loudHist.filter(Boolean).length;
        if (!relay && barge && state === "speaking" && loudRun >= 5) {   // you, in 5 of the last 7 frames (~0.5 s)
          loudRun = 0; loudHist = []; stopPlayback(); send({ type: "barge_in" });
          for (const f of pre) ws.send(f);
          pre = []; ws.send(e.data); return;
        }
        if (speaker) {                                                // don't send our own echo
          pre.push(e.data); if (pre.length > 6) pre.shift();
          return;
        }
      }
      pre = [];
      ws.send(e.data);
    };
    const sink = ctx.createGain(); sink.gain.value = 0;            // keeps the worklet running, silently
    src.connect(micAnalyser); src.connect(micNode); micNode.connect(sink); sink.connect(ctx.destination);
    if (!outGain) {
      outGain = ctx.createGain(); outAnalyser = ctx.createAnalyser(); outAnalyser.fftSize = 512;
      outGain.connect(outAnalyser); outAnalyser.connect(ctx.destination);
    }
    inCall = true; muted = false; leak = 0; standby = sb; sbHang = 0; sbPre = [];
    localStorage.setItem("kav_standby", sb ? "1" : "0");
    updateButtons();
    send({ type: "call_start", standby: sb });
    try { wakeLock = await navigator.wakeLock?.request("screen"); } catch (_) {}
  } catch (err) {
    console.error(err);
    toast(window.isSecureContext ? `Microphone unavailable: ${err.message || err}` :
          "The microphone needs HTTPS — open the https://….ts.net link from the QR code.", 6000);
    endCall(false);
  }
}

function endCall(notify = true) {
  if (notify) send({ type: "call_end" });
  inCall = false; standby = false;
  if (notify) localStorage.setItem("kav_standby", "0");
  stopPlayback();
  if (micNode) { micNode.port.onmessage = null; micNode.disconnect(); micNode = null; }
  if (micStream) { micStream.getTracks().forEach((t) => t.stop()); micStream = null; }
  micAnalyser = null;
  if (wakeLock) { wakeLock.release().catch(() => {}); wakeLock = null; }
  $("confirm").style.display = "none";
  updateButtons();
}

// ---------------------------------------------------------------- playback (24 kHz int16)
function playPcm(buf) {
  if (!ctx || !inCall) return;
  const pcm = new Int16Array(buf);
  const audio = ctx.createBuffer(1, pcm.length, 24000);
  const ch = audio.getChannelData(0);
  for (let i = 0; i < pcm.length; i++) ch[i] = pcm[i] / 32768;
  const src = ctx.createBufferSource();
  src.buffer = audio; src.connect(outGain);
  const t = Math.max(ctx.currentTime + 0.06, nextTime);
  if (nextTime < ctx.currentTime) { playStart = t; loudHist = []; }   // playback starts (again) now
  src.start(t); nextTime = t + audio.duration;
  sources.push(src);
  src.onended = () => { sources = sources.filter((s) => s !== src); };
}

function stopPlayback() {
  for (const s of sources) { try { s.stop(); } catch (_) {} }
  sources = []; nextTime = 0;
}

// ---------------------------------------------------------------- tiny markdown (escaped first)
function esc(s) { return s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])); }
function inline(s) {
  return esc(s)
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>")
    .replace(/(^|[^*])\*([^*\s][^*]*)\*/g, "$1<i>$2</i>");
}
function markdown(md) {
  const out = [], lines = md.split("\n");
  let code = null, para = [];
  const flush = () => { if (para.length) { out.push(`<p>${para.map(inline).join("<br>")}</p>`); para = []; } };
  for (const line of lines) {
    if (/^\s*```/.test(line)) {
      if (code === null) { flush(); code = []; } else { out.push(`<pre><code>${esc(code.join("\n"))}</code></pre>`); code = null; }
    } else if (code !== null) code.push(line);
    else if (/^\s*$/.test(line)) flush();
    else if (/^\s*---+\s*$/.test(line)) { flush(); out.push("<hr>"); }
    else if (/^#{1,6}\s/.test(line)) { flush(); out.push(`<p><b>${inline(line.replace(/^#+\s*/, ""))}</b></p>`); }
    else para.push(line.replace(/^\s*[-*]\s+/, "• "));
  }
  if (code !== null) out.push(`<pre><code>${esc(code.join("\n"))}</code></pre>`);
  flush();
  return out.join("");
}

// ---------------------------------------------------------------- orb
const canvas = $("orb"), g = canvas.getContext("2d");
let c1 = [58, 63, 77], c2 = [91, 98, 117], wobble = 0.02, spin = 0.2, level = 0, angle = 0, last = performance.now();
const hex = (h) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16));
const lerp = (a, b, t) => a + (b - a) * t;
function rms(an) {
  if (!an) return 0;
  const d = new Float32Array(an.fftSize); an.getFloatTimeDomainData(d);
  let s = 0; for (const v of d) s += v * v; return Math.sqrt(s / d.length);
}
function frame(now) {
  const dt = Math.min(0.05, (now - last) / 1000); last = now;
  const [p, s, w, sp] = PALETTE[state];
  const P = hex(p), S = hex(s);
  c1 = c1.map((v, i) => lerp(v, P[i], 0.08)); c2 = c2.map((v, i) => lerp(v, S[i], 0.08));
  wobble = lerp(wobble, w, 0.08); spin = lerp(spin, sp, 0.08);
  let target = 0;
  if (state === "speaking") target = Math.min(1, rms(outAnalyser) * 6);
  else if (state === "listening" || state === "confirm") target = muted ? 0 : Math.min(1, rms(micAnalyser) * 8);
  level = lerp(level, target, target > level ? 0.35 : 0.08);
  angle += spin * dt;

  const W = canvas.width, cx = W / 2, cy = W / 2, R = W * 0.3 * (1 + level * 0.12);
  g.clearRect(0, 0, W, W);
  const rgba = (c, a) => `rgba(${c[0] | 0},${c[1] | 0},${c[2] | 0},${a})`;
  // halo
  let gr = g.createRadialGradient(cx, cy, R * 0.6, cx, cy, R * 1.65);
  gr.addColorStop(0, rgba(c1, 0.35 + level * 0.25)); gr.addColorStop(1, rgba(c1, 0));
  g.fillStyle = gr; g.beginPath(); g.arc(cx, cy, R * 1.65, 0, Math.PI * 2); g.fill();
  // wobbling body
  const t = now / 1000;
  g.beginPath();
  for (let i = 0; i <= 96; i++) {
    const a = (i / 96) * Math.PI * 2;
    const r = R * (1 + (wobble + level * 0.06) * (Math.sin(a * 3 + t * 1.7 + angle) * 0.6 + Math.sin(a * 5 - t * 2.3) * 0.4));
    const x = cx + Math.cos(a) * r, y = cy + Math.sin(a) * r;
    i ? g.lineTo(x, y) : g.moveTo(x, y);
  }
  const ox = Math.cos(angle) * R * 0.25, oy = Math.sin(angle) * R * 0.25;
  gr = g.createRadialGradient(cx + ox, cy + oy, R * 0.05, cx, cy, R * 1.05);
  gr.addColorStop(0, rgba(c2.map((v) => lerp(v, 255, 0.22)), 0.62));
  gr.addColorStop(0.45, rgba(c2, 0.30 + level * 0.2));
  gr.addColorStop(1, rgba(c1, 0.85));
  g.fillStyle = gr; g.fill();
  // core
  gr = g.createRadialGradient(cx, cy, 0, cx, cy, R * 0.55);
  gr.addColorStop(0, `rgba(255,255,255,${(45 + 90 * level) / 255})`); gr.addColorStop(1, "rgba(255,255,255,0)");
  g.fillStyle = gr; g.beginPath(); g.arc(cx, cy, R * 0.55, 0, Math.PI * 2); g.fill();
  requestAnimationFrame(frame);
}
requestAnimationFrame(frame);

// ---------------------------------------------------------------- controls
$("call").onclick = () => {
  if (offline) return OFF.busy() ? OFF.stop() : OFF.listen();
  if (inCall && !standby) endCall(); else startCall(false);
};
$("talk").onclick = () => {                     // while Kav speaks: stop it and listen to you
  if (offline) return OFF.busy() ? OFF.stop() : OFF.listen();
  if (state === "speaking") { stopPlayback(); send({ type: "barge_in" }); } else send({ type: "talk" });
};
let wakeSolo = false;
$("sb").onclick = () => {                       // "Hey Kav" standby
  if (offline) {
    wakeSolo = OFF.wake(!wakeSolo); localStorage.setItem("kav_wake_solo", wakeSolo ? "1" : "0");
    if (wakeSolo) toast("Say “Hey Kav” — the phone listens while this app is open", 4000);
    return updateButtons();
  }
  if (inCall && standby) { endCall(); return; }
  startCall(true);
  toast("Say “Hey Kav” — keep this app open (the screen stays on)", 4000);
};
$("barge").onclick = () => {
  barge = !barge; localStorage.setItem("kav_barge", barge ? "1" : "0"); updateButtons();
  toast(barge ? "Talking while Kav speaks interrupts it" : "Kav finishes speaking before it listens");
};
$("waTalk").onclick = async () => {
  const on = !(wa.talk && wa.source === "phone");
  if (on && !inCall) await startCall();          // the phone's mic is needed
  send({ type: "wa_talk", on });
};
$("waTake").onclick = async () => {
  if (!inCall) await startCall();
  send({ type: "wa_takeover" });
};
$("waEnd").onclick = () => { if (confirm(`End the WhatsApp call with ${wa.name}?`)) send({ type: "wa_end" }); };
$("orb").onclick = () => {
  if (offline) return OFF.busy() ? OFF.stop() : OFF.listen();
  if (inCall) send({ type: "talk" });
};
$("mute").onclick = () => { muted = !muted; updateButtons(); };
$("spk").onclick = async () => {
  speaker = !speaker; localStorage.setItem("kav_speaker", speaker ? "1" : "0"); updateButtons();
  if (inCall) { endCall(); await startCall(); }      // the mic has to be reopened with the new setting
};
$("listen").onclick = () => {
  const on = listen === "0";
  localStorage.setItem("kav_listen", on ? "1" : "0");
  send({ type: "listen_calls", on, user: true });
};
// ---------------------------------------------------------------- 📷 a photo for Kav (a poster, a bill, a note…)
// Kav looks at it with what's typed in the box (or pulls out events, payments, to-dos and asks what to do).
$("photo").onclick = () => $("photoIn").click();
$("photoIn").onchange = async () => {
  const f = $("photoIn").files[0]; $("photoIn").value = "";
  if (!f) return;
  try {
    const bmp = await createImageBitmap(f);
    const k = Math.min(1, 1600 / Math.max(bmp.width, bmp.height));
    const c = document.createElement("canvas"); c.width = Math.round(bmp.width * k); c.height = Math.round(bmp.height * k);
    c.getContext("2d").drawImage(bmp, 0, 0, c.width, c.height);
    const url = c.toDataURL("image/jpeg", 0.85);
    send({ type: "photo", jpg: url.slice(url.indexOf(",") + 1), text: $("text").value.trim() });
    $("text").value = "";
    $("you").textContent = "📷"; toast("Photo sent to Kav");
  } catch (e) { toast(`Couldn't read the photo: ${e.message || e}`, 5000); }
};
$("allow").onclick = () => send({ type: "confirm", ok: true });
$("deny").onclick = () => send({ type: "confirm", ok: false });
$("ask").onsubmit = (e) => {
  e.preventDefault();
  const t = $("text").value.trim();
  if (t) { offline ? OFF.ask(t) : send({ type: "text", text: t }); $("text").value = ""; $("text").blur(); }
};
function goneQuiet() {                          // screen off / app hidden: Kav stops talking, the task goes on
  stopPlayback();
  if (inCall) send({ type: "phone_hidden" });
}
document.addEventListener("visibilitychange", async () => {
  if (document.visibilityState === "visible" && inCall) {   // the OS drops the lock when hidden
    try { wakeLock = await navigator.wakeLock?.request("screen"); } catch (_) {}
  }
  if (document.visibilityState === "hidden") goneQuiet();
});
window.addEventListener("pagehide", goneQuiet);

// ---------------------------------------------------------------- the phone's camera: video call + hand menu
// Kav sees you through this camera (the PC gets small JPEG frames); the hand menu runs on the PC on the same
// frames, and the ring is drawn here. Each hand has its own menu: open palm = open it, move = point,
// pinch / rest = pick, fist = back.
let camStream = null, camVideo = false, camHands = false, camTimer = null, gItems = [], gState = null;
const grab = document.createElement("canvas");
function sendCamState() { send({ type: "phone_cam", video: camVideo, hands: camHands, aspect: innerWidth / innerHeight }); }
async function setCamera(video, hands) {
  camVideo = video; camHands = hands;
  const need = video || hands;
  if (need && !camStream) {
    try {
      camStream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: "user", width: { ideal: 1280 }, height: { ideal: 720 } }, audio: false });
    } catch (err) {
      camVideo = camHands = false; updateButtons();
      toast(window.isSecureContext ? `Camera unavailable: ${err.message || err}. Allow the camera for this site.` :
            "The camera needs HTTPS — open the https://….ts.net link from the QR code.", 6000);
      return;
    }
    $("cam").srcObject = camStream;
    try { await $("cam").play(); } catch (_) {}
  }
  clearInterval(camTimer); camTimer = null;
  leak = 0;                                        // the camera changes the mic: learn the echo again
  if (need) camTimer = setInterval(sendFrame, hands ? 100 : 350);   // the hand menu needs ~10 pictures a second
  else if (camStream) {
    camStream.getTracks().forEach((t) => t.stop()); camStream = null; $("cam").srcObject = null;
    gState = null; drawRing();
  }
  $("stage").classList.toggle("cam", need);
  sendCamState();
  if (video && !inCall) await startCall();       // a video call: voice too
  updateButtons();
}
function sendFrame() {
  const v = $("cam");
  if (!ws || ws.readyState !== 1 || !v.videoWidth || ws.bufferedAmount > 150000) return;
  // video: sharper pictures, so face recognition knows you (it was set up with the PC's webcam)
  const w = camVideo ? 720 : 480, h = Math.round(w * v.videoHeight / v.videoWidth);
  grab.width = w; grab.height = h; grab.getContext("2d").drawImage(v, 0, 0, w, h);
  const url = grab.toDataURL("image/jpeg", camVideo ? 0.8 : 0.6);
  send({ type: "frame", jpg: url.slice(url.indexOf(",") + 1) });
}
const RING = 0.34, ITEM = 0.085, CENTER = 0.13, REACH = 1.4;   // same as kav/hands.py (PHONE_RING, PHONE_ITEM, CENTER, REACH)
function ringCenters(n, W, H) {                  // same layout as kav/hands.py ring_centers: item 0 on top, clockwise
  const r = RING * Math.min(W, H);
  return Array.from({ length: n }, (_, i) => {
    const a = -Math.PI / 2 + 2 * Math.PI * i / n;
    return [W / 2 + r * Math.cos(a), H / 2 + r * Math.sin(a)];
  });
}
const SIDE = { right: ["Right hand", "35,213,255"], left: ["Left hand", "245,165,36"] };
let ringFade = 1, ringAnim = 0;
function drawRing() {
  const c = $("ring"), dpr = window.devicePixelRatio || 1, W = innerWidth, H = innerHeight;
  if (c.width !== Math.round(W * dpr) || c.height !== Math.round(H * dpr)) { c.width = Math.round(W * dpr); c.height = Math.round(H * dpr); }
  const g = c.getContext("2d");
  g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, W, H);
  if (!gState) return;
  const list = (gState.menus || [gState]).filter((m) => m.open || m.arming > 0);
  const opened = list.filter((m) => m.open);
  if (opened.length) { g.fillStyle = `rgba(0,0,0,${0.45 * ringFade})`; g.fillRect(0, 0, W, H); }
  for (const m of list) {
    if (opened.length === 2 && m.open) {         // both hands: each ring on its own side (stacked on a tall screen)
      const right = m.side === "right";
      if (W >= H) drawOne(g, m, W * (right ? 0.72 : 0.28), H / 2, 0.7, W, H);
      else drawOne(g, m, W / 2, H * (right ? 0.3 : 0.72), 0.62, W, H);
    } else drawOne(g, m, W / 2, H / 2, 1, W, H);
  }
}
function drawOne(g, st, cx, cy, k, W, H) {
  const font = (px, bold) => `${bold ? "600 " : ""}${px}px -apple-system, "Segoe UI", Roboto, sans-serif`;
  g.textAlign = "center"; g.textBaseline = "middle";
  if (!st.open) {                                // palm held: a ring fills where the hand is
    if (st.hand) {
      const [name, rgb] = SIDE[st.arming_side] || SIDE.right, x = st.hand[0] * W, y = st.hand[1] * H;
      g.lineWidth = 5; g.lineCap = "round";
      g.strokeStyle = `rgba(${rgb},.3)`; g.beginPath(); g.arc(x, y, 30, 0, 2 * Math.PI); g.stroke();
      g.strokeStyle = `rgb(${rgb})`; g.beginPath(); g.arc(x, y, 30, -Math.PI / 2, -Math.PI / 2 + 2 * Math.PI * st.arming); g.stroke();
      g.fillStyle = "#fff"; g.font = font(12, true); g.fillText(name, x, y + 46);
    }
    return;
  }
  const [name, rgb] = SIDE[st.side] || SIDE.right, col = (al) => `rgba(${rgb},${al})`;
  const f = ringFade, S = Math.min(W, H) * k, items = st.items || [], crumbs = st.crumbs || [], R0 = RING * S;
  const other = () => {                          // the other hand: pinch = pick, fist = back
    if (!st.other) return;
    g.setLineDash([4, 4]); g.lineWidth = 2; g.strokeStyle = "rgba(255,255,255,.55)";
    g.beginPath(); g.arc(st.other[0] * W, st.other[1] * H, 14, 0, 2 * Math.PI); g.stroke(); g.setLineDash([]);
  };
  if (st.slider) {                               // adjusting (volume, scroll…): the knob follows the hand
    const top = cy - R0 * REACH, bottom = cy + R0 * REACH, ky = cy + ((st.pointer || [0, 0])[1]) * R0;
    g.lineCap = "round"; g.lineWidth = 12;
    g.strokeStyle = col(0.3); g.beginPath(); g.moveTo(cx, top); g.lineTo(cx, bottom); g.stroke();
    g.strokeStyle = col(0.9); g.beginPath(); g.moveTo(cx, cy); g.lineTo(cx, ky); g.stroke();
    g.fillStyle = "#fff"; g.beginPath(); g.arc(cx, ky, 13, 0, 2 * Math.PI); g.fill();
    const v = st.slider.value || 0;
    g.font = "34px sans-serif"; g.fillText(st.slider.icon || "•", cx, top - 58);
    g.font = font(17, true); g.fillText(`${st.slider.label || ""} ${v > 0 ? "+" : ""}${v || ""}`, cx, top - 24);
    g.fillStyle = "rgba(230,237,247,.8)"; g.font = font(12);
    g.fillText("move your hand up / down · pinch = done", cx, bottom + 26);
    other();
    return;
  }
  const n = items.length;
  g.lineWidth = R0 * 0.5; g.strokeStyle = col(0.12 * f);
  g.beginPath(); g.arc(cx, cy, R0, 0, 2 * Math.PI); g.stroke();
  if (st.hover != null && n) {                   // the hovered item's slice
    const span = 2 * Math.PI / n, mid = -Math.PI / 2 + st.hover * span, cr = CENTER * S * 1.05, out = R0 * 1.32;
    g.beginPath(); g.arc(cx, cy, out, mid - span / 2, mid + span / 2); g.arc(cx, cy, cr, mid + span / 2, mid - span / 2, true);
    g.closePath(); g.fillStyle = col(0.22 + 0.25 * (st.dwell || 0)); g.fill();
  }
  const cr = CENTER * S;
  g.beginPath(); g.arc(cx, cy, cr, 0, 2 * Math.PI); g.fillStyle = "rgba(10,15,27,.88)"; g.fill();
  g.lineWidth = 1.5; g.strokeStyle = col(1); g.stroke();
  g.fillStyle = col(1); g.font = font(13, true);
  g.fillText(crumbs.length ? crumbs.join(" › ").slice(0, 22) : name, cx, cy - 20);
  g.fillStyle = "rgba(230,237,247,.75)"; g.font = font(10);
  if (st.now && !crumbs.length) {                // the media menu shows what's playing
    const t = st.now.split(" – ");
    g.fillText(t[0].slice(0, 24), cx, cy + 2); if (t[1]) g.fillText(t[1].slice(0, 24), cx, cy + 18);
  } else {
    g.fillText("move → point", cx, cy - 2); g.fillText("pinch / rest = pick", cx, cy + 12); g.fillText("fist = back", cx, cy + 26);
  }
  const R = Math.min(ITEM, RING * Math.sin(Math.PI / Math.max(n, 2)) * 0.92) * S, grow = 0.6 + 0.4 * f;
  ringCenters(n, W, H).forEach(([x0, y0], i) => {
    const x = cx + (x0 - W / 2) * grow * k, y = cy + (y0 - H / 2) * grow * k;
    const hov = st.hover === i, r = R * (hov ? 1.14 : 1), it = items[i];
    g.beginPath(); g.arc(x, y, r, 0, 2 * Math.PI);
    g.fillStyle = hov ? col(0.7) : "rgba(10,15,27,.9)"; g.fill();
    if (it.back) g.setLineDash([4, 3]);
    g.lineWidth = hov ? 2.5 : 1.5; g.strokeStyle = col(1); g.stroke(); g.setLineDash([]);
    if (it.branch || it.slider) {
      if (it.slider) g.setLineDash([2, 3]);
      g.beginPath(); g.arc(x, y, r + 4, 0, 2 * Math.PI); g.lineWidth = 1.5; g.stroke(); g.setLineDash([]);
    }
    if (hov && st.dwell > 0) {
      g.beginPath(); g.arc(x, y, r + 8, -Math.PI / 2, -Math.PI / 2 + 2 * Math.PI * st.dwell);
      g.lineWidth = 4; g.lineCap = "round"; g.strokeStyle = "#fff"; g.stroke();
    }
    g.fillStyle = "#fff";
    g.font = `${Math.round(r * 0.6)}px sans-serif`; g.fillText(it.icon || "•", x, y - r * 0.2);
    g.font = font(Math.max(9, Math.round(r * 0.26)), true);
    g.fillText((it.label || "") + (it.branch ? " ›" : it.slider ? " ↕" : ""), x, y + r * 0.45);
  });
  other();
  if (st.pointer) {                              // the cursor: where your hand points, from the centre
    const x = cx + st.pointer[0] * R0, y = cy + st.pointer[1] * R0;
    g.strokeStyle = col(0.35); g.lineWidth = 2; g.beginPath(); g.moveTo(cx, cy); g.lineTo(x, y); g.stroke();
    const gr = g.createRadialGradient(x, y, 0, x, y, 22);
    gr.addColorStop(0, col(0.85)); gr.addColorStop(1, col(0));
    g.fillStyle = gr; g.beginPath(); g.arc(x, y, 22, 0, 2 * Math.PI); g.fill();
    g.fillStyle = "#fff"; g.beginPath(); g.arc(x, y, 5, 0, 2 * Math.PI); g.fill();
  }
}
function growRing() {                            // each new ring grows in
  ringFade = 0; cancelAnimationFrame(ringAnim);
  const tick = () => { ringFade = Math.min(1, ringFade + 0.12); drawRing(); if (ringFade < 1) ringAnim = requestAnimationFrame(tick); };
  ringAnim = requestAnimationFrame(tick);
}
$("vid").onclick = () => setCamera(!camVideo, camHands);
$("pcscreen").onclick = () => KavScreen.start();
KavScreen.attach((o) => send(o));
$("hands").onclick = () => {
  if (!camHands) toast("Open your palm to the camera and hold it a moment", 3500);
  setCamera(camVideo, !camHands);
};
window.addEventListener("resize", () => { if (camStream) sendCamState(); drawRing(); });

// ---------------------------------------------------------------- the PC's tray menu (☰)
const openSubs = new Set();
let lastMenu = { status: "", items: [] };
function phoneItems(box) {                       // offline mode lives on the phone, so it's shown here too
  const d = document.createElement("div"); d.className = "msec"; d.textContent = "This phone"; box.appendChild(d);
  const on = OFF.configured(), info = OFF.info();
  const b = document.createElement("button");
  b.className = "mi" + (on ? " on" : "");
  const tip = on ? `When the PC is off, Kav answers here (${esc(info.model)}, synced ${esc(info.synced || "?")}). ` +
                   "Your API key is kept on this phone." :
                   "Kav answers on the phone when the PC is off. With the PC connected, the API key is copied from it; " +
                   "without it, you paste your own key here (it stays on this phone).";
  b.innerHTML = `<span class="ic">☁</span><span class="tx">Offline mode<span class="tip">${tip}</span></span><span class="sw"></span>`;
  b.onclick = () => {
    if (on) { if (confirm("Turn offline mode off and remove the API key from this phone?")) { OFF.clear(); toast("Offline mode off"); renderMenu(lastMenu); } return; }
    if (!connected) {                              // the PC is off: paste the key yourself, it stays on this phone
      const tr = (navigator.language || "").startsWith("tr");
      const key = (prompt(tr ? "Bilgisayar kapalı. Anthropic API anahtarını yapıştır (sk-ant-…). Sadece bu telefonda saklanır."
                             : "The PC is off. Paste your Anthropic API key (sk-ant-…). It's kept on this phone only.") || "").trim();
      if (!key) return;
      if (!/^sk-ant-[A-Za-z0-9_\-]{20,}$/.test(key)) { toast(tr ? "Bu bir Anthropic API anahtarına benzemiyor" : "That doesn't look like an Anthropic API key", 4000); return; }
      OFF.setConfig({ key, name: localStorage.getItem("kav_name") || "Kav", lang: tr ? "tr" : "en",
                      synced: tr ? "PC bağlanınca" : "when the PC connects" });
      toast(tr ? "Offline mod açık: bilgisayar bağlanınca bilgilerin de eşitlenir" : "Offline mode is on; it syncs with the PC when it connects", 5000);
      renderMenu(lastMenu); updateButtons();
      return;
    }
    send({ type: "offline_setup" });
  };
  box.appendChild(b);
  const item = (icon, label, tip, onclick, on) => {
    const x = document.createElement("button");
    x.className = "mi" + (on ? " on" : "");
    x.innerHTML = `<span class="ic">${icon}</span><span class="tx">${label}<span class="tip">${tip}</span></span>` +
                  (on !== undefined ? '<span class="sw"></span>' : "");
    x.onclick = onclick; box.appendChild(x);
  };
  const N = window.KavNative;
  if (N) {                                         // inside the Kav Android app
    item("👂", "Listen when the app is closed", "“Hey Kav” with the screen off, notifications, location reminders.",
         () => { N.setBackground(!N.background()); renderMenu(lastMenu); }, N.background());
    if (!N.batteryOk()) item("🔋", "Don't let Android stop Kav", "Battery setting: lets Kav keep listening in the background.",
                             () => N.batterySettings());
  } else if (/Android/i.test(navigator.userAgent)) {
    item("📲", "Install the Kav app", "Listens for “Hey Kav” with the screen off, real notifications. Then come back and tap “Open in the Kav app”.",
         () => { location.href = "/kav.apk"; });
    if (token) item("↗", "Open in the Kav app", "Pairs the app with this PC (once).",
                    () => { location.href = `kav://pair?u=${encodeURIComponent(location.origin)}&t=${encodeURIComponent(token)}`; });
  }
}
function renderMenu(ev) {
  lastMenu = ev;
  $("mStatus").textContent = offline ? "The PC is off — only the phone's own settings" : (ev.status || "");
  const box = $("mItems"); box.innerHTML = "";
  if (offline || !ev.items || !ev.items.length) {
    if (!offline) { const p = document.createElement("div"); p.className = "mi"; p.textContent = connected ? "Loading the PC's menu…" : "The PC isn't connected."; box.appendChild(p); }
    phoneItems(box); return;
  }
  const entry = (e, inSub) => {
    const b = document.createElement("button");
    b.className = "mi" + (e.checked ? " on" : "") + (inSub && e.kind === "toggle" ? " choice" : "");
    b.disabled = e.enabled === false;
    const tip = e.tip ? `<span class="tip">${esc(e.tip)}</span>` : "";
    const right = e.kind === "toggle" && !inSub ? `<span class="sw"></span>`
      : e.kind === "sub" ? `<span class="val">${esc(e.value || "")} ${openSubs.has(e.id) ? "▴" : "▾"}</span>` : "";
    b.innerHTML = `<span class="ic">${e.icon || ""}</span><span class="tx">${esc(e.label)}${tip}</span>${right}`;
    b.onclick = () => {
      if (e.kind === "sub") { openSubs.has(e.id) ? openSubs.delete(e.id) : openSubs.add(e.id); renderMenu(ev); return; }
      if (e.confirm && !confirm(`${e.label}?`)) return;
      if (e.kind === "toggle") { e.checked = !e.checked; b.classList.toggle("on", e.checked); }
      send({ type: "menu_do", id: e.id });
    };
    return b;
  };
  for (const e of ev.items) {
    if (e.kind === "section") {
      const d = document.createElement("div"); d.className = "msec"; d.textContent = e.label; box.appendChild(d); continue;
    }
    box.appendChild(entry(e, false));
    if (e.kind === "sub") {
      const s = document.createElement("div"); s.className = "subs" + (openSubs.has(e.id) ? " open" : "");
      for (const c of e.items) if (c.kind !== "section") s.appendChild(entry(c, true));
      box.appendChild(s);
    }
  }
  phoneItems(box);
}
$("menuBtn").onclick = () => { $("sheet").classList.add("open"); renderMenu(lastMenu); send({ type: "menu" }); };

// ---------------------------------------------------------------- jobs asked on the phone while the PC was off
function showDeferred() {
  const n = OFF.deferred().length, box = $("later");
  box.style.display = n ? "block" : "none";
  if (!n) return;
  $("laterText").textContent = connected ? `${n} job${n > 1 ? "s" : ""} you asked while the PC was off: do ${n > 1 ? "them" : "it"} now?`
                                         : `${n} job${n > 1 ? "s" : ""} waiting for the PC`;
  $("laterRun").style.display = connected ? "" : "none";
}
$("laterRun").onclick = () => { send({ type: "offline_tasks", tasks: OFF.deferred() }); OFF.clearDeferred(); showDeferred(); };
$("laterDrop").onclick = () => { if (confirm("Forget these jobs?")) { OFF.clearDeferred(); showDeferred(); } };
OFF.attach({
  setState, toast, offline: () => offline, deferredChanged: showDeferred,
  showYou: (t) => { $("you").textContent = t ? `“${t}”` : ""; },
  showAnswer: (t) => { $("answer").innerHTML = markdown(t || ""); $("log").scrollTop = 1e9; },
  status: (t) => { $("status").textContent = t || ""; },
});
if (window.KavNative && token) window.KavNative.pair(location.origin, token);   // the app's background listener uses it
if ("serviceWorker" in navigator && window.isSecureContext) navigator.serviceWorker.register("/sw.js").catch(() => {});
$("sheet").onclick = (e) => { if (e.target.id === "sheet") $("sheet").classList.remove("open"); };

setState("offline"); updateButtons(); connect();
