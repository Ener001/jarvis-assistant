// Keeps the Kav app on the phone, so it still opens when the PC (which serves it) is off.
// Network first (an update on the PC shows up at once), the saved copy when the PC doesn't answer.
const CACHE = "kav-v4";
const SHELL = ["/", "/static/app.js", "/static/offline.js", "/static/screen.js", "/static/vcall.js", "/static/worklet.js", "/static/icon.svg", "/manifest.webmanifest"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});
self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((ks) => Promise.all(ks.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});
self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin || url.pathname === "/ws") return;
  const key = url.pathname;                       // app.js?v=13 and app.js are the same file here
  e.respondWith((async () => {
    const cache = await caches.open(CACHE);
    try {
      // an unreachable PC over Tailscale can hang for a long time: give up after 3 s
      const res = await Promise.race([fetch(e.request), new Promise((_, no) => setTimeout(() => no(new Error("timeout")), 3000))]);
      if (res.ok && SHELL.includes(key)) cache.put(key, res.clone());
      return res;
    } catch (err) {
      const hit = await cache.match(key);
      if (hit) return hit;
      throw err;
    }
  })());
});
