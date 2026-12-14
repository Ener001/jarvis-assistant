"use strict";
// Offline Kav: when the PC is off, the phone answers by itself.
// The brain is the Claude API, called straight from the phone with the key the PC handed over when you turned
// offline mode on (☰ menu on the phone). Speech uses the phone's own recognition and voice. What it can do here:
// talk, search the web, weather, where you are, timers; anything that needs the PC is queued (defer_to_pc) and
// offered to the PC when it's back.

(function () {
  const STORE = "kav_offline", TASKS = "kav_deferred", LOG = "kav_offline_log";
  const API = "https://api.anthropic.com/v1/messages";
  let cfg = null, ui = null, history = [], busy = false, abort = null;
  let rec = null, recWant = null, wakeOn = false, timers = [];

  try { cfg = JSON.parse(localStorage.getItem(STORE) || "null"); } catch (_) { cfg = null; }

  const tr = () => (cfg && cfg.lang) === "tr";
  const T = (en, trk) => (tr() ? trk : en);
  const locale = () => (tr() ? "tr-TR" : (navigator.language || "en-US"));

  // ------------------------------------------------------------------ setup
  function setConfig(info) {              // from the PC: offline_config (key only the first time)
    const key = info.key || (cfg && cfg.key) || "";
    if (!key) return false;
    cfg = { key, model: info.model || "claude-haiku-5-5", prompt: info.prompt || "", name: info.name || "Kav",
            lang: info.lang || "en", synced: info.synced || "" };
    localStorage.setItem(STORE, JSON.stringify(cfg));
    return true;
  }
  function clear() { cfg = null; localStorage.removeItem(STORE); history = []; }

  // ------------------------------------------------------------------ tools that run on the phone
  function position() {
    return new Promise((ok) => {
      if (!("geolocation" in navigator)) return ok(null);
      navigator.geolocation.getCurrentPosition((p) => ok(p.coords), () => ok(null),
                                               { enableHighAccuracy: true, maximumAge: 60000, timeout: 10000 });
    });
  }
  async function placeName(lat, lon) {
    try {
      const r = await fetch(`https://nominatim.openstreetmap.org/reverse?format=jsonv2&zoom=16&lat=${lat}&lon=${lon}` +
                            `&accept-language=${tr() ? "tr" : "en"}`);
      const j = await r.json();
      return j.display_name || "";
    } catch (_) { return ""; }
  }
  const WMO = { 0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "overcast", 45: "fog", 48: "fog", 51: "light drizzle",
    53: "drizzle", 55: "heavy drizzle", 61: "light rain", 63: "rain", 65: "heavy rain", 71: "light snow", 73: "snow",
    75: "heavy snow", 80: "rain showers", 81: "rain showers", 82: "violent rain showers", 95: "thunderstorm",
    96: "thunderstorm with hail", 99: "thunderstorm with hail" };
  async function weather(place) {
    let lat, lon, where = place || "";
    if (place) {
      const r = await fetch(`https://geocoding-api.open-meteo.com/v1/search?count=1&name=${encodeURIComponent(place)}` +
                            `&language=${tr() ? "tr" : "en"}`);
      const j = await r.json();
      if (!j.results || !j.results.length) return { error: `place not found: ${place}` };
      ({ latitude: lat, longitude: lon } = j.results[0]);
      where = `${j.results[0].name}, ${j.results[0].country || ""}`;
    } else {
      const c = await position();
      if (!c) return { error: "location unavailable (allow location for this site)" };
      lat = c.latitude; lon = c.longitude; where = "your location";
    }
    const r = await fetch(`https://api.open-meteo.com/v1/forecast?latitude=${lat}&longitude=${lon}&timezone=auto` +
      "&current=temperature_2m,apparent_temperature,weather_code,wind_speed_10m,precipitation" +
      "&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code&forecast_days=3");
    const j = await r.json();
    const d = j.daily || {};
    return {
      where, now: { temp_c: j.current?.temperature_2m, feels_c: j.current?.apparent_temperature,
                    sky: WMO[j.current?.weather_code] || j.current?.weather_code, wind_kmh: j.current?.wind_speed_10m },
      days: (d.time || []).map((t, i) => ({ date: t, min_c: d.temperature_2m_min[i], max_c: d.temperature_2m_max[i],
                                            rain_pct: d.precipitation_probability_max[i], sky: WMO[d.weather_code[i]] })),
    };
  }
  function chime() {
    try {
      const c = new (window.AudioContext || window.webkitAudioContext)();
      [[880, 0], [1175, 0.22], [880, 0.6], [1175, 0.82]].forEach(([f, t]) => {
        const o = c.createOscillator(), g = c.createGain();
        o.frequency.value = f; g.gain.setValueAtTime(0.5, c.currentTime + t);
        g.gain.exponentialRampToValueAtTime(0.001, c.currentTime + t + 0.4);
        o.connect(g); g.connect(c.destination); o.start(c.currentTime + t); o.stop(c.currentTime + t + 0.45);
      });
      setTimeout(() => c.close(), 2000);
    } catch (_) {}
    if (navigator.vibrate) navigator.vibrate([300, 150, 300, 150, 500]);
  }
  function setTimer(seconds, label) {
    const s = Math.max(1, Math.min(24 * 3600, Math.round(Number(seconds) || 0)));
    const due = Date.now() + s * 1000;
    const id = setTimeout(() => {
      timers = timers.filter((x) => x.id !== id);
      chime();
      const text = label || T("Time's up", "Süre doldu");
      ui && ui.toast(`⏰ ${text}`, 15000);
      speak(text);
    }, s * 1000);
    timers.push({ id, due, label });
    return { ok: true, rings_at: new Date(due).toLocaleTimeString(), note: "rings only while the Kav app stays open" };
  }
  function offlineLog() { try { return JSON.parse(localStorage.getItem(LOG) || "[]"); } catch (_) { return []; } }
  function deferred() { try { return JSON.parse(localStorage.getItem(TASKS) || "[]"); } catch (_) { return []; } }
  function clearDeferred() { localStorage.removeItem(TASKS); }

  const TOOLS = [
    { type: "web_search_20250305", name: "web_search", max_uses: 3 },
    { name: "get_location", description: "Where the user is now (phone GPS): coordinates and the address.",
      input_schema: { type: "object", properties: {} } },
    { name: "get_weather", description: "Current weather and the next 3 days. No place = where the user is.",
      input_schema: { type: "object", properties: { place: { type: "string", description: "city or place name" } } } },
    { name: "set_timer", description: "A timer / reminder on the phone after some seconds (rings only while the app is open).",
      input_schema: { type: "object", properties: { seconds: { type: "number" }, label: { type: "string" } },
                      required: ["seconds"] } },
    { name: "defer_to_pc", description: "Queue a task that needs the PC (WhatsApp, files, apps, email, music on the PC...)" +
      " to be done when the PC is back on. Write it as a full instruction in the user's words.",
      input_schema: { type: "object", properties: { task: { type: "string" } }, required: ["task"] } },
  ];
  async function runTool(name, input) {
    try {
      if (name === "get_location") {
        const c = await position();
        if (!c) return { error: "location unavailable (allow location for this site)" };
        return { lat: c.latitude, lon: c.longitude, accuracy_m: Math.round(c.accuracy || 0),
                 address: await placeName(c.latitude, c.longitude) };
      }
      if (name === "get_weather") return await weather((input.place || "").trim());
      if (name === "set_timer") return setTimer(input.seconds, input.label);
      if (name === "defer_to_pc") {
        const list = deferred(); list.push(String(input.task || "").slice(0, 1000));
        localStorage.setItem(TASKS, JSON.stringify(list.slice(-10)));
        ui && ui.deferredChanged();
        return { ok: true, queued: list.length };
      }
      return { error: `unknown tool ${name}` };
    } catch (e) { return { error: String(e.message || e) }; }
  }

  // ------------------------------------------------------------------ the brain
  function trimHistory() {
    // keep the last ~12 user turns; cut only before a plain user message so tool calls stay paired
    const starts = history.map((m, i) => (m.role === "user" && typeof m.content === "string" ? i : -1)).filter((i) => i >= 0);
    if (starts.length > 12) history = history.slice(starts[starts.length - 12]);
  }
  async function call(body) {
    abort = new AbortController();
    const r = await fetch(API, {
      method: "POST", signal: abort.signal,
      headers: { "content-type": "application/json", "x-api-key": cfg.key, "anthropic-version": "2023-06-01",
                 "anthropic-dangerous-direct-browser-access": "true" },
      body: JSON.stringify(body),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) {
      const msg = (j.error && j.error.message) || `HTTP ${r.status}`;
      const err = new Error(msg); err.status = r.status; throw err;
    }
    return j;
  }
  async function ask(text) {
    if (!cfg) return;
    if (busy) stop();
    busy = true;
    stopSpeak();
    ui.setState("thinking"); ui.showYou(text); ui.showAnswer("");
    history.push({ role: "user", content: text });
    trimHistory();
    const now = new Date().toLocaleString(tr() ? "tr-TR" : undefined, { dateStyle: "full", timeStyle: "short" });
    // set up on the phone alone (PC off, key pasted): a basic prompt until the PC syncs the full one
    const base = cfg.prompt || T(
      `You are ${cfg.name}, the user's personal assistant, talking through their phone while their PC is off: PC ` +
      "tasks (files, WhatsApp, apps, email) can't be done now; queue them with defer_to_pc and say so. Your replies " +
      "are spoken: short and natural, no lists or markdown.",
      `Sen ${cfg.name}'sın, kullanıcının kişisel asistanı. Şu an telefondan konuşuyorsun ve bilgisayar kapalı: ` +
      "bilgisayardaki işleri (dosyalar, WhatsApp, uygulamalar, e-posta) şimdi yapamazsın; böyle bir isteği defer_to_pc " +
      "ile sıraya koy ve bunu söyle. Cevapların sesli okunur: kısa ve doğal konuş, Türkçe cevap ver, liste ve markdown kullanma.");
    const system = `${base}\n\nNow: ${now}. Timers you set: ${timers.length}.`;
    let quick = true, answer = "";
    try {
      for (let step = 0; step < 8; step++) {
        const body = { model: cfg.model, max_tokens: 1500, system, messages: history, tools: TOOLS };
        if (quick) { body.thinking = { type: "disabled" }; body.output_config = { effort: "low" }; }
        let res;
        try { res = await call(body); }
        catch (e) {
          if (e.status === 400 && quick) { quick = false; step--; continue; }   // a model without these options
          throw e;
        }
        history.push({ role: "assistant", content: res.content });            // unchanged (thinking blocks too)
        const said = res.content.filter((b) => b.type === "text").map((b) => b.text).join("").trim();
        if (said) { answer = said; ui.showAnswer(answer); }
        if (res.stop_reason === "pause_turn") continue;                       // a long web search: carry on
        if (res.stop_reason !== "tool_use") break;
        const results = [];
        for (const b of res.content.filter((x) => x.type === "tool_use")) {
          ui.status(T("Working: ", "Çalışıyor: ") + b.name.replace(/_/g, " "));
          results.push({ type: "tool_result", tool_use_id: b.id, content: JSON.stringify(await runTool(b.name, b.input || {})) });
        }
        ui.status("");
        history.push({ role: "user", content: results });
      }
      if (!answer) answer = T("Done.", "Tamam.");
      busy = false;
      try {                                     // the PC gets this conversation when it's back (one memory)
        const l = offlineLog(); l.push({ at: new Date().toISOString().slice(0, 16).replace("T", " "), q: text, a: answer });
        localStorage.setItem(LOG, JSON.stringify(l.slice(-30)));
      } catch (_) {}
      speak(answer);
    } catch (e) {
      busy = false; ui.status("");
      if (e.name === "AbortError") { ui.setState("idle"); return; }
      // a broken turn: drop it so the next question starts clean
      while (history.length && !(history[history.length - 1].role === "user" && typeof history[history.length - 1].content === "string")) history.pop();
      history.pop();
      const msg = e.status === 401 ? T("The API key was refused. Set offline mode up again from the PC.",
                                       "API anahtarı reddedildi. Çevrimdışı modu bilgisayardan yeniden kur.")
        : !navigator.onLine ? T("No internet on the phone.", "Telefonda internet yok.")
        : T(`Couldn't answer: ${e.message || e}`, `Cevap veremedim: ${e.message || e}`);
      ui.showAnswer(msg); ui.setState("error"); speak(msg);
    }
  }
  function stop() {
    if (abort) { try { abort.abort(); } catch (_) {} }
    busy = false; stopSpeak();
  }

  // ------------------------------------------------------------------ voice out (the phone's own voice)
  let voice = null;
  function pickVoice() {
    const vs = speechSynthesis.getVoices(), want = locale().toLowerCase();
    voice = vs.find((v) => v.lang.toLowerCase() === want) || vs.find((v) => v.lang.toLowerCase().startsWith(want.slice(0, 2))) || null;
  }
  if ("speechSynthesis" in window) { pickVoice(); speechSynthesis.onvoiceschanged = pickVoice; }
  function plain(md) {
    return md.replace(/```[\s\S]*?```/g, "").replace(/[*_`#>]/g, "").replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
             .replace(/https?:\/\/\S+/g, "").replace(/\n+/g, ". ").slice(0, 1500);
  }
  // In the Android app (window.KavNative) the WebView has neither speech synthesis nor recognition: the app's
  // own TextToSpeech / SpeechRecognizer do it and call back _spoken / _heard / _recEnd.
  const Native = window.KavNative || null;
  let nativeTalk = null;                         // what to do when the app's voice finishes
  function say(text, done) {                     // -> false when there's no voice at all
    if (Native) {
      nativeTalk = done;
      if (Native.speak(text, locale())) return true;
      nativeTalk = null; return false;
    }
    if (!("speechSynthesis" in window)) return false;
    const u = new SpeechSynthesisUtterance(text);
    u.lang = locale(); if (voice) u.voice = voice;
    u.onend = u.onerror = done;
    speechSynthesis.speak(u);
    return true;
  }
  function speak(text) {
    stopSpeak();
    if (!text || !say(plain(text), () => { ui.setState("idle"); afterSpeak(); })) { ui.setState("idle"); afterSpeak(); return; }
    ui.setState("speaking");
  }
  function stopSpeak() {
    if (Native) { nativeTalk = null; Native.stopSpeak(); }
    else if ("speechSynthesis" in window) speechSynthesis.cancel();
  }
  function speaking() { return Native ? !!nativeTalk : ("speechSynthesis" in window && speechSynthesis.speaking); }

  // ------------------------------------------------------------------ voice in (the phone's speech recognition)
  // the app's recognizer, shaped like the browser's SpeechRecognition (one at a time)
  let nativeRec = null;
  class NativeSR {
    start() { nativeRec = this; Native.listen(this.lang || locale()); if (this.onstart) this.onstart(); }
    stop() { this.abort(); }
    abort() { if (nativeRec !== this) return; nativeRec = null; Native.stopListen(); setTimeout(() => this.onend && this.onend(), 0); }
  }
  const SR = Native ? NativeSR : (window.SpeechRecognition || window.webkitSpeechRecognition);
  function fold(s) {             // same idea as jarvis/speech/voice_wake.py: Kav, Kaf, Cav, Jarvis, Çarvis…
    return s.toLowerCase().normalize("NFD").replace(/[̀-ͯ]/g, "").replace(/ı/g, "i")
      .replace(/[cgqjç]/g, "k").replace(/[wfb]/g, "v").replace(/z/g, "s").replace(/y/g, "i").replace(/(.)\1+/g, "$1");
  }
  function findName(text) {      // -> the request after the name ("" = just the name), or null
    const words = text.split(/\s+/).filter(Boolean), f = words.map(fold);
    for (let i = 0; i < f.length && i < 4; i++) {
      const w = f[i].replace(/[^a-z]/g, "");
      if (["kav", "kev", "hikav", "heikav", "karvis", "arvis", "kervis", "kavis"].includes(w) || w.endsWith("karvis")) {
        return words.slice(i + 1).join(" ").replace(/^[,.!?\s]+/, "");
      }
    }
    return null;
  }
  function recognizer(continuous) {
    const r = new SR();
    r.lang = locale(); r.interimResults = true; r.continuous = continuous; r.maxAlternatives = 1;
    return r;
  }
  function listen() {              // one request: tap the orb / Talk
    if (!SR) { ui.toast(T("This browser can't do speech recognition — type instead.",
                          "Bu tarayıcı konuşma tanıyamıyor, yazarak sor."), 5000); return; }
    stopRec(); stop();
    const r = rec = recognizer(false);
    let final = "";
    r.onstart = () => ui.setState("listening");
    r.onresult = (e) => {
      let t = "";
      for (const res of e.results) t += res[0].transcript;
      ui.showYou(t);
      if (e.results[e.results.length - 1].isFinal) final = t;
    };
    r.onerror = (e) => { if (e.error === "not-allowed") ui.toast(T("Allow the microphone for this site.", "Bu site için mikrofona izin ver."), 5000); };
    r.onend = () => {
      if (rec === r) rec = null;
      if (final.trim()) ask(final.trim()); else { ui.setState("idle"); afterSpeak(); }
    };
    try { r.start(); } catch (_) {}
  }
  function stopRec() { if (rec) { const r = rec; rec = null; r.onend = null; try { r.abort(); } catch (_) {} } }

  // "Hey Kav" with the PC off: the phone's recognizer listens in a loop (only while the app is open)
  function wake(on) {
    wakeOn = !!on && !!SR;
    if (!wakeOn) { stopRec(); return false; }
    afterSpeak();
    return true;
  }
  function afterSpeak() {          // back to waiting for "Hey Kav" when nothing else is going on
    if (!wakeOn || busy || rec || speaking() || !cfg || !ui.offline()) return;
    const r = rec = recognizer(true);
    let heard = null;
    r.onresult = (e) => {
      const res = e.results[e.results.length - 1];
      if (!res.isFinal) return;
      const got = findName(res[0].transcript.trim());
      if (got !== null) { heard = got; try { r.stop(); } catch (_) {} }
    };
    r.onerror = () => {};
    r.onend = () => {
      if (rec === r) rec = null;
      if (heard !== null) {
        if (heard.split(/\s+/).length >= 2) ask(heard);
        else if (!say(T("Yes?", "Efendim?"), () => listen())) listen();
      } else setTimeout(afterSpeak, 300);                     // the recognizer stops after a pause: start again
    };
    try { r.start(); } catch (_) { rec = null; }
  }

  window.KavOffline = {
    configured: () => !!(cfg && cfg.key), info: () => cfg && { model: cfg.model, synced: cfg.synced, name: cfg.name },
    setConfig, clear, attach: (hooks) => { ui = hooks; }, ask, listen, stop, speak, stopSpeak, wake,
    deferred, clearDeferred, offlineLog, clearLog: () => localStorage.removeItem(LOG), busy: () => busy || !!rec || speaking(), canListen: () => !!SR,
    sleep: () => { stop(); stopRec(); },
    // callbacks from the Android app
    _spoken: () => { const f = nativeTalk; nativeTalk = null; if (f) f(); },
    _heard: (text, final) => {
      const r = nativeRec; if (!r || !r.onresult) return;
      r.onresult({ results: [Object.assign([{ transcript: text }], { isFinal: !!final })] });
    },
    _recEnd: (err) => {
      const r = nativeRec; if (!r) return;
      nativeRec = null;
      if (err && r.onerror) r.onerror({ error: err });
      if (r.onend) r.onend();
    },
  };
})();
