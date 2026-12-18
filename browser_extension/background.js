// Kav Browser Bridge: a WebSocket to the Kav app on this PC (127.0.0.1 only). Kav asks for tabs,
// page contents and actions; everything runs through the DOM, so the user's mouse and keyboard stay free.
const URL_BASE = "ws://127.0.0.1:18766/ext?token=";
let ws = null, connected = false;

async function token() { return (await chrome.storage.local.get("token")).token || ""; }

async function connect() {
  if (ws && (ws.readyState === 0 || ws.readyState === 1)) return;
  const t = await token();
  if (!t) return;
  // another connect() may have started while we awaited the token: don't open a second socket
  if (ws && (ws.readyState === 0 || ws.readyState === 1)) return;
  let sock;
  try { sock = new WebSocket(URL_BASE + encodeURIComponent(t) + "&v=" + chrome.runtime.getManifest().version); } catch (e) { return; }
  ws = sock;
  // handlers use their own socket: a closing old socket must not clear the current one
  sock.onopen = () => { if (ws === sock) connected = true; };
  sock.onclose = () => { if (ws === sock) { connected = false; ws = null; } };
  sock.onerror = () => {};
  sock.onmessage = async (ev) => {
    let msg; try { msg = JSON.parse(ev.data); } catch (e) { return; }
    if (msg.type === "ping") return;
    let reply;
    try { reply = {id: msg.id, ok: true, result: await handle(msg)}; }
    catch (e) { reply = {id: msg.id, ok: false, error: String(e && e.message || e)}; }
    if (sock.readyState === 1) sock.send(JSON.stringify(reply));
  };
}

// keep the service worker (and the socket) alive; reconnect when Kav restarts
setInterval(() => { if (ws && ws.readyState === 1) ws.send('{"type":"ping"}'); else connect(); }, 20000);
chrome.alarms.create("kav", {periodInMinutes: 0.5});
chrome.alarms.onAlarm.addListener(connect);
chrome.runtime.onStartup.addListener(connect);
chrome.runtime.onInstalled.addListener(connect);
connect();

chrome.runtime.onMessage.addListener((m, _s, reply) => {
  if (m.type === "status") token().then((t) => reply({connected, hasToken: !!t}));
  if (m.type === "set_token") chrome.storage.local.set({token: m.token}).then(() => {
    if (ws) try { ws.close(); } catch (e) {}
    ws = null; connected = false; connect(); reply({});
  });
  return true;
});

async function tabFor(id) {
  if (id) return await chrome.tabs.get(id);
  const [t] = await chrome.tabs.query({active: true, lastFocusedWindow: true});
  if (!t) throw new Error("no open tab");
  return t;
}

async function inPage(tabId, func, args = []) {
  const [r] = await chrome.scripting.executeScript({target: {tabId}, func, args});
  if (r && r.result && r.result.error) throw new Error(r.result.error);
  return r ? r.result : null;
}

function waitLoaded(tabId, ms = 15000) {
  return new Promise((resolve) => {
    const done = () => { chrome.tabs.onUpdated.removeListener(on); clearTimeout(timer); resolve(); };
    const on = (id, info) => { if (id === tabId && info.status === "complete") done(); };
    const timer = setTimeout(done, ms);
    chrome.tabs.onUpdated.addListener(on);
    chrome.tabs.get(tabId).then((t) => { if (t.status === "complete") done(); }).catch(done);
  });
}

async function handle(m) {
  switch (m.type) {
    case "tabs": {
      const tabs = await chrome.tabs.query({});
      return tabs.map((t) => ({id: t.id, title: t.title, url: t.url, active: t.active, window: t.windowId,
                               audible: !!t.audible, muted: !!(t.mutedInfo && t.mutedInfo.muted)}));
    }
    case "open": {
      // new tabs open in the background (active: false) so the user's screen doesn't change
      let t;
      if (m.new_tab !== false) t = await chrome.tabs.create({url: m.url, active: false});
      else t = await chrome.tabs.update((await tabFor(m.tab_id)).id, {url: m.url});
      await waitLoaded(t.id);
      t = await chrome.tabs.get(t.id);
      return {id: t.id, title: t.title, url: t.url};
    }
    case "close": await chrome.tabs.remove(m.tab_id); return "closed";
    case "back": { const t = await tabFor(m.tab_id); await chrome.tabs.goBack(t.id); await waitLoaded(t.id); return "ok"; }
    case "read": { const t = await tabFor(m.tab_id); return Object.assign({id: t.id}, await inPage(t.id, pageRead, [m.max_chars || 12000])); }
    case "act": { const t = await tabFor(m.tab_id); const r = await inPage(t.id, pageAct, [m.action, m.ref, m.value || "", !!m.submit]);
                  await new Promise((r) => setTimeout(r, 600)); await waitLoaded(t.id, 8000); return r; }
    default: throw new Error("unknown request " + m.type);
  }
}

// ---- run inside the page -------------------------------------------------------------------------------
function pageRead(maxChars) {
  const vis = (el) => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== "hidden" && s.display !== "none"; };
  const labelOf = (el) => {
    const tag = el.tagName;
    const isField = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";
    let t = el.getAttribute("aria-label") || "";
    const by = el.getAttribute("aria-labelledby");
    if (!t && by) t = by.split(/\s+/).map((i) => (document.getElementById(i) || {}).innerText || "").join(" ");
    if (!t && isField && el.id) { const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) t = l.innerText; }
    if (!t && isField && el.closest("label")) t = el.closest("label").innerText;
    if (!t) t = el.getAttribute("placeholder") || "";
    if (!t && !isField) t = el.innerText || "";
    if (!t && tag === "INPUT" && /^(submit|button)$/i.test(el.type)) t = el.value || "";
    if (!t) t = el.getAttribute("title") || el.getAttribute("alt") || el.getAttribute("name") || "";
    return t.replace(/\s+/g, " ").trim().slice(0, 80);
  };
  const sel = "a[href],button,input:not([type=hidden]),textarea,select,[role=button],[role=link],[role=tab],[role=menuitem],[role=checkbox],[contenteditable=true],summary";
  const els = [...document.querySelectorAll(sel)].filter(vis).slice(0, 250);
  const items = els.map((el, i) => {
    const ref = String(i + 1);
    el.setAttribute("data-kav-ref", ref);
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute("type") || "").toLowerCase();
    const ac = (el.getAttribute("autocomplete") || "").toLowerCase();
    const secret = type === "password" || /cc-|current-password|new-password|one-time-code/.test(ac);
    const kind = tag === "a" ? "link" : tag === "select" ? "select" : (tag === "input" || tag === "textarea" || el.isContentEditable)
      ? (type === "checkbox" || type === "radio" ? type : type === "submit" || type === "button" ? "button" : "field") : "button";
    const it = {ref, kind, label: labelOf(el)};
    if (kind === "field" && !secret && el.value) it.value = String(el.value).slice(0, 60);
    if (secret) it.secret = true;
    if (kind === "checkbox" || kind === "radio") it.checked = el.checked;
    if (kind === "select") it.options = [...el.options].slice(0, 30).map((o) => o.text.trim());
    if (tag === "a") it.href = el.href.slice(0, 120);
    return it;
  });
  document.querySelectorAll("[data-kav-ref]").forEach((el) => { if (!els.includes(el)) el.removeAttribute("data-kav-ref"); });
  const text = (document.body ? document.body.innerText : "").replace(/\n{3,}/g, "\n\n").slice(0, maxChars);
  return {title: document.title, url: location.href, text, elements: items};
}

function pageAct(action, ref, value, submit) {
  if (action === "scroll") { window.scrollBy(0, value === "up" ? -window.innerHeight * 0.8 : window.innerHeight * 0.8); return {done: "scrolled"}; }
  const el = document.querySelector(`[data-kav-ref="${ref}"]`);
  if (!el) return {error: "element " + ref + " is gone; read the page again"};
  const type = (el.getAttribute("type") || "").toLowerCase();
  const ac = (el.getAttribute("autocomplete") || "").toLowerCase();
  const nm = ((el.getAttribute("name") || "") + " " + (el.id || "")).toLowerCase();
  if ((action === "type" || action === "select") &&
      (type === "password" || /cc-|current-password|new-password|one-time-code/.test(ac) || /card.?num|cvv|cvc|iban|password|passwd/.test(nm)))
    return {error: "Kav never fills passwords, card numbers or codes; the user types those themselves"};
  el.scrollIntoView({block: "center"});
  if (action === "click") {
    el.click();
    return {done: "clicked"};
  }
  if (action === "type") {
    el.focus();
    if (el.isContentEditable) { el.textContent = value; }
    else {
      const proto = el.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
      Object.getOwnPropertyDescriptor(proto, "value").set.call(el, value);   // works with React-controlled inputs
    }
    el.dispatchEvent(new Event("input", {bubbles: true}));
    el.dispatchEvent(new Event("change", {bubbles: true}));
    if (submit) {
      const opts = {key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true};
      el.dispatchEvent(new KeyboardEvent("keydown", opts));
      el.dispatchEvent(new KeyboardEvent("keypress", opts));
      el.dispatchEvent(new KeyboardEvent("keyup", opts));
      if (el.form) { if (el.form.requestSubmit) el.form.requestSubmit(); else el.form.submit(); }
    }
    return {done: "typed"};
  }
  if (action === "select") {
    const opt = [...el.options].find((o) => o.text.trim().toLowerCase() === value.toLowerCase() || o.value === value)
      || [...el.options].find((o) => o.text.toLowerCase().includes(value.toLowerCase()));
    if (!opt) return {error: "no option " + value};
    el.value = opt.value;
    el.dispatchEvent(new Event("change", {bubbles: true}));
    return {done: "selected " + opt.text.trim()};
  }
  if (action === "scroll") { window.scrollBy(0, value === "up" ? -window.innerHeight * 0.8 : window.innerHeight * 0.8); return {done: "scrolled"}; }
  return {error: "unknown action " + action};
}
