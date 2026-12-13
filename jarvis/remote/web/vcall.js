"use strict";
// Video call with Kav on the phone: the camera full screen with the HUD over it (time, weather, CPU / RAM / GPU,
// the agent's mission, Kav's state and subtitles) and big buttons. The PC sends the numbers (hud_info, ~every
// 10 s while the video call is on); state and subtitles come from the same events the app already shows.
(function () {
  const $ = (id) => document.getElementById(id);
  const tr = (navigator.language || "").startsWith("tr");
  const T = (en, t) => (tr ? t : en);
  const box = document.createElement("div");
  box.id = "vhud";
  box.innerHTML = `
    <div class="vt"><div id="vClock"></div><div id="vDate"></div></div>
    <div class="vr"><div id="vWeather"></div><div id="vGauges"></div></div>
    <div id="vMission"></div>
    <div class="vb">
      <div id="vState"><i></i><span></span></div>
      <div id="vWho"></div><div id="vSub"></div>
      <div class="vbtns">
        <button id="vTalk">🎙</button><button id="vHands">✋</button><button id="vEnd">📴</button>
      </div>
    </div>`;
  document.body.appendChild(box);
  const css = document.createElement("style");
  css.textContent = `
    body.vcall #stage.cam #cam { position:fixed; inset:0; width:100vw; height:100vh; aspect-ratio:auto;
      border-radius:0; border:0; z-index:5; object-fit:cover; }
    #vhud { display:none; position:fixed; inset:0; z-index:8; pointer-events:none; color:#fff;
      font-family:-apple-system,"Segoe UI",Roboto,sans-serif; }
    body.vcall #vhud { display:block; }
    #vhud .vt { position:absolute; left:16px; top:calc(12px + env(safe-area-inset-top)); text-shadow:0 1px 6px #000; }
    #vClock { font:600 30px Consolas,monospace; letter-spacing:.04em; }
    #vDate { color:#7dd3fc; font-size:13px; }
    #vhud .vr { position:absolute; right:16px; top:calc(14px + env(safe-area-inset-top)); text-align:right;
      text-shadow:0 1px 6px #000; }
    #vWeather { font:600 17px sans-serif; }
    #vGauges { display:flex; gap:8px; justify-content:flex-end; margin-top:6px; }
    .g { width:38px; height:38px; border-radius:50%; display:grid; place-items:center; font:600 10px Consolas,monospace;
      background:conic-gradient(var(--c) calc(var(--v) * 1%), rgba(255,255,255,.15) 0); position:relative; }
    .g::before { content:""; position:absolute; inset:4px; border-radius:50%; background:rgba(5,8,15,.75); }
    .g b { position:relative; line-height:1; text-align:center; } .g small { display:block; font-size:7px; color:#94a3b8; }
    #vMission { position:absolute; left:50%; transform:translateX(-50%); top:calc(80px + env(safe-area-inset-top));
      max-width:86vw; padding:5px 12px; border-radius:14px; background:rgba(6,12,24,.75); border:1px solid #38bdf8;
      font-size:12px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; display:none; }
    #vhud .vb { position:absolute; left:0; right:0; bottom:0; padding:14px 16px calc(14px + env(safe-area-inset-bottom));
      background:linear-gradient(transparent, rgba(0,0,0,.72) 35%); }
    #vState { display:flex; align-items:center; gap:8px; font:600 11px Consolas,monospace; letter-spacing:.08em; color:#38bdf8; }
    #vState i { width:10px; height:10px; border-radius:50%; background:currentColor; box-shadow:0 0 10px currentColor; }
    #vWho { margin-top:8px; font:10px Consolas,monospace; color:#94a3b8; }
    #vSub { font-size:17px; line-height:1.35; max-height:4.1em; overflow:hidden; text-shadow:0 1px 4px #000; }
    .vbtns { display:flex; gap:14px; justify-content:center; margin-top:12px; pointer-events:auto; }
    .vbtns button { width:58px; height:58px; border-radius:50%; font-size:24px; border:0; background:rgba(24,33,58,.85); color:#fff; }
    .vbtns #vEnd { background:#c0283b; }`;
  document.head.appendChild(css);

  const COLORS = { listening: "#2dd4bf", thinking: "#a78bfa", speaking: "#38bdf8", confirm: "#f59e0b", idle: "#38bdf8" };
  const months = ["Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran", "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık"];
  const days = ["Pazar", "Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi"];
  function clock() {
    const d = new Date();
    $("vClock").textContent = d.toTimeString().slice(0, 5);
    $("vDate").textContent = tr ? `${days[d.getDay()]}, ${d.getDate()} ${months[d.getMonth()]}`
                                : d.toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "long" });
  }
  setInterval(clock, 5000); clock();

  // state and subtitles: the same texts the app shows (#state, #you, #answer), mirrored here
  function sync() {
    if (!document.body.classList.contains("vcall")) return;
    const st = ($("state") && $("state").textContent || "").trim();
    const key = st.toLowerCase();
    const col = Object.entries(COLORS).find(([k]) => key.includes(k))?.[1] || "#38bdf8";
    $("vState").style.color = col;
    $("vState").querySelector("span").textContent = st.toUpperCase();
    const you = ($("you") && $("you").textContent || "").trim(), ans = ($("answer") && $("answer").innerText || "").trim();
    const speaking = key.includes("speak") || (!key.includes("listen") && !key.includes("think") && ans);
    $("vWho").textContent = speaking && ans ? "KAV" : you ? T("YOU", "SEN") : "";
    $("vSub").textContent = (speaking && ans ? ans : you.replace(/^“|”$/g, "")).slice(-260);
  }
  ["state", "you", "answer"].forEach((id) => { const el = $(id); if (el) new MutationObserver(sync).observe(el, { childList: true, subtree: true, characterData: true }); });

  // video call on / off: follows the app's video button
  function follow() {
    const on = !!($("vid") && $("vid").classList.contains("on"));
    document.body.classList.toggle("vcall", on);
    if (on) sync();
  }
  const vid = $("vid");
  if (vid) new MutationObserver(follow).observe(vid, { attributes: true, attributeFilter: ["class"] });
  follow();
  $("vTalk").onclick = () => $("talk") && $("talk").click();
  $("vHands").onclick = () => $("hands") && $("hands").click();
  $("vEnd").onclick = () => $("vid") && $("vid").click();

  function gauge(label, v) {
    if (v == null) return "";
    const c = v >= 85 ? "#f59e0b" : "#38bdf8";
    return `<div class="g" style="--v:${Math.round(v)};--c:${c}"><b>${Math.round(v)}<small>${label}</small></b></div>`;
  }
  function onEvent(ev) {
    if (ev.type !== "hud_info") return false;
    $("vWeather").textContent = ev.temp != null ? `${ev.temp}°  ${ev.desc || ""}` : "";
    $("vGauges").innerHTML = gauge("CPU", ev.cpu) + gauge("RAM", ev.ram) + gauge("GPU", ev.gpu);
    const m = $("vMission");
    m.style.display = ev.mission ? "block" : "none";
    m.textContent = ev.mission ? "🤖 " + ev.mission : "";
    return true;
  }
  window.KavVcall = { onEvent };
})();
