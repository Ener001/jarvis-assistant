"use strict";
// The PC's screen on the phone, used like a tablet (PC side: jarvis/remote/screenshare.py).
// One finger: tap = click, double tap = double click, long press = right click, drag = drag (left button held).
// Two fingers: move = scroll, pinch = zoom the view (then two-finger move pans it). ⌨ = keyboard, keys bar,
// 🖥 = next monitor, ✕ = close. Frames come as binary websocket messages starting with "KAVSCRN1".

(function () {
  const MAGIC = "KAVSCRN1";
  let send = null, open = false, img = null, frameW = 16, frameH = 9;
  let view = { s: 1, x: 0, y: 0 };                          // zoom / pan of the picture (CSS transform)
  const box = document.createElement("div");
  box.id = "rscreen";
  box.innerHTML = `
    <div id="rsWrap"><canvas id="rsCanvas"></canvas></div>
    <div id="rsBar">
      <button data-k="esc">Esc</button><button data-k="tab">Tab</button><button data-k="win">⊞</button>
      <button data-k="alt+tab">Alt⇥</button><button data-k="ctrl+c">⌃C</button><button data-k="ctrl+v">⌃V</button>
      <button data-k="ctrl+z">⌃Z</button><button data-k="backspace">⌫</button><button data-k="enter">⏎</button>
      <button id="rsKbd">⌨</button><button id="rsMon">🖥</button><button id="rsFit">⤢</button>
      <button id="rsClose">✕</button>
    </div>
    <input id="rsInput" autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false">
    <div id="rsHint"></div>`;
  document.body.appendChild(box);
  const canvas = box.querySelector("#rsCanvas"), ctx2d = canvas.getContext("2d"), wrap = box.querySelector("#rsWrap");
  const input = box.querySelector("#rsInput"), hint = box.querySelector("#rsHint");
  const css = document.createElement("style");
  css.textContent = `
    #rscreen { display:none; position:fixed; inset:0; z-index:60; background:#000; flex-direction:column; }
    #rscreen.on { display:flex; }
    #rsWrap { flex:1; overflow:hidden; position:relative; touch-action:none; }
    #rsCanvas { position:absolute; left:0; top:0; transform-origin:0 0; image-rendering:auto; }
    #rsBar { display:flex; gap:4px; padding:6px; background:#0b1020; overflow-x:auto; flex:0 0 auto; }
    #rsBar button { flex:0 0 auto; min-width:44px; padding:9px 8px; font-size:14px; border-radius:9px;
                    background:#18213a; color:#dfe7ff; border:1px solid #26314f; }
    #rsBar #rsClose { background:#5a1a24; }
    #rsInput { position:fixed; left:-1000px; top:0; opacity:0; width:10px; }
    #rsHint { position:absolute; left:50%; top:10px; transform:translateX(-50%); color:#cfe; font-size:13px;
              background:rgba(0,0,0,.55); padding:4px 10px; border-radius:10px; pointer-events:none;
              transition:opacity .4s; opacity:0; }`;
  document.head.appendChild(css);

  function say(t, ms = 1500) { hint.textContent = t; hint.style.opacity = 1; clearTimeout(say.t); say.t = setTimeout(() => (hint.style.opacity = 0), ms); }

  // ---------------------------------------------------------------- frames
  function fit() {
    const r = wrap.getBoundingClientRect();
    const s = Math.min(r.width / frameW, r.height / frameH);
    canvas.style.width = frameW * s + "px"; canvas.style.height = frameH * s + "px";
    view.base = s;
    view.s = 1; view.x = (r.width - frameW * s) / 2; view.y = (r.height - frameH * s) / 2;
    apply();
  }
  function apply() {
    canvas.style.transform = `translate(${view.x}px, ${view.y}px) scale(${view.s})`;
  }
  async function frame(buf) {
    if (!open) return;
    const dv = new DataView(buf);
    const id = dv.getUint32(8);
    const blob = new Blob([new Uint8Array(buf, 12)], { type: "image/jpeg" });
    try {
      const bmp = await createImageBitmap(blob);
      if (bmp.width !== canvas.width || bmp.height !== canvas.height) {
        canvas.width = bmp.width; canvas.height = bmp.height;
        if (bmp.width / bmp.height !== frameW / frameH) { frameW = bmp.width; frameH = bmp.height; fit(); }
      }
      ctx2d.drawImage(bmp, 0, 0);
      bmp.close && bmp.close();
    } catch (_) {}
    send({ type: "screen_ack", id });                       // the PC sends the next picture only after this
  }
  function isFrame(buf) {
    if (!(buf instanceof ArrayBuffer) || buf.byteLength < 12) return false;
    const b = new Uint8Array(buf, 0, 8);
    for (let i = 0; i < 8; i++) if (b[i] !== MAGIC.charCodeAt(i)) return false;
    return true;
  }

  // ---------------------------------------------------------------- touches -> mouse / keys on the PC
  function at(t) {                                            // a touch -> 0..1 of the PC's screen
    const r = canvas.getBoundingClientRect();
    return { x: (t.clientX - r.left) / r.width, y: (t.clientY - r.top) / r.height };
  }
  const inp = (o) => send(Object.assign({ type: "screen_input" }, o));
  let one = null, two = null, lastTap = 0, longT = null, moveT = 0;
  wrap.addEventListener("touchstart", (e) => {
    e.preventDefault();
    if (e.touches.length === 1) {
      const t = e.touches[0], p = at(t);
      one = { sx: t.clientX, sy: t.clientY, p, dragging: false, long: false };
      longT = setTimeout(() => {                              // long press = right click
        if (one && !one.dragging) { one.long = true; inp({ kind: "click", button: "right", ...one.p }); say("Sağ tık"); if (navigator.vibrate) navigator.vibrate(30); }
      }, 550);
    } else if (e.touches.length === 2) {
      clearTimeout(longT);
      if (one && one.dragging) inp({ kind: "up", ...one.p });
      one = null;
      const [a, b] = e.touches;
      two = { d: Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY), cx: (a.clientX + b.clientX) / 2,
              cy: (a.clientY + b.clientY) / 2, s: view.s, x: view.x, y: view.y, mode: null, acc: 0, accx: 0 };
    }
  }, { passive: false });
  wrap.addEventListener("touchmove", (e) => {
    e.preventDefault();
    if (one && e.touches.length === 1) {
      const t = e.touches[0];
      if (!one.dragging && !one.long && Math.hypot(t.clientX - one.sx, t.clientY - one.sy) > 10) {
        clearTimeout(longT);
        one.dragging = true;
        inp({ kind: "down", ...one.p });                     // drag: the left button held from where it began
      }
      if (one.dragging && Date.now() - moveT > 30) {
        moveT = Date.now();
        one.p = at(t);
        inp({ kind: "move", ...one.p });
      }
    } else if (two && e.touches.length === 2) {
      const [a, b] = e.touches;
      const d = Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY);
      const cx = (a.clientX + b.clientX) / 2, cy = (a.clientY + b.clientY) / 2;
      if (!two.mode) {
        if (Math.abs(d / two.d - 1) > 0.12) two.mode = "zoom";
        else if (Math.hypot(cx - two.cx, cy - two.cy) > 12) two.mode = view.s > 1.05 ? "pan" : "scroll";
      }
      if (two.mode === "zoom") {
        const s = Math.min(6, Math.max(1, two.s * d / two.d));
        view.x = cx - (two.cx - two.x) * s / two.s; view.y = cy - (two.cy - two.y) * s / two.s; view.s = s; apply();
      } else if (two.mode === "pan") {
        view.x = two.x + cx - two.cx; view.y = two.y + cy - two.cy; apply();
      } else if (two.mode === "scroll") {
        const dy = cy - (two.ly ?? two.cy), dx = cx - (two.lx ?? two.cx);
        two.ly = cy; two.lx = cx;
        two.acc += dy; two.accx += dx;
        if (Math.abs(two.acc) >= 30 || Math.abs(two.accx) >= 30) {          // ~30 px of finger = one notch
          const mid = at({ clientX: cx, clientY: cy });
          inp({ kind: "scroll", dy: Math.round(two.acc / 30) * 120, dx: -Math.round(two.accx / 30) * 120, ...mid });
          two.acc %= 30; two.accx %= 30;
        }
      }
    }
  }, { passive: false });
  wrap.addEventListener("touchend", (e) => {
    e.preventDefault();
    clearTimeout(longT);
    if (one && e.touches.length === 0) {
      if (one.dragging) inp({ kind: "up", ...one.p });
      else if (!one.long) {
        const now = Date.now();
        if (now - lastTap < 320) { inp({ kind: "click", count: 2, ...one.p }); lastTap = 0; }
        else { inp({ kind: "click", ...one.p }); lastTap = now; }
      }
      one = null;
    }
    if (e.touches.length < 2) two = null;
  }, { passive: false });

  // keyboard: whatever is typed goes to the PC as text; the bar sends keys
  input.addEventListener("input", () => {
    const v = input.value;
    if (v) { inp({ kind: "text", text: v }); input.value = ""; }
  });
  input.addEventListener("keydown", (e) => {
    const k = { Enter: "enter", Backspace: "backspace", Tab: "tab", Escape: "esc", ArrowLeft: "left",
                ArrowRight: "right", ArrowUp: "up", ArrowDown: "down", Delete: "delete" }[e.key];
    if (k && !input.value) { e.preventDefault(); inp({ kind: "key", keys: k }); }
  });
  box.querySelectorAll("#rsBar button[data-k]").forEach((b) => (b.onclick = () => inp({ kind: "key", keys: b.dataset.k })));
  box.querySelector("#rsKbd").onclick = () => { input.focus(); say("Klavye: yazdığın bilgisayara gider"); };
  box.querySelector("#rsMon").onclick = () => { inp({ kind: "monitor" }); say("Sonraki ekran"); };
  box.querySelector("#rsFit").onclick = fit;
  box.querySelector("#rsClose").onclick = () => close(true);
  addEventListener("resize", () => open && fit());

  function start() {
    if (!send) return;
    open = true;
    box.classList.add("on");
    fit();
    const dpr = devicePixelRatio || 1;
    send({ type: "screen_start", w: Math.round(innerWidth * dpr), h: Math.round(innerHeight * dpr) });
    say("Dokun = tık · basılı tut = sağ tık · iki parmak = kaydır / yakınlaştır", 4000);
  }
  function close(tellPc) {
    if (!open) return;
    open = false;
    box.classList.remove("on");
    input.blur();
    if (tellPc && send) send({ type: "screen_stop" });
  }
  function onEvent(ev) {
    if (ev.type === "screen_open") start();
    else if (ev.type === "screen_start") { frameW = ev.w; frameH = ev.h; fit(); }
    else if (ev.type === "screen_end") { close(false); if (ev.why && ev.why !== "phone" && ev.why !== "restart") say(ev.why); }
    else return false;
    return true;
  }
  window.KavScreen = { attach: (fn) => { send = fn; }, isFrame, frame, start, close, onEvent, isOpen: () => open };
})();
