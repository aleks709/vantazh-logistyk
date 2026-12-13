// Service worker: кешує статичні файли, сторінки завжди беруться з сервера (дані мають бути актуальні)
const CACHE = "vl-static-v2";
const ASSETS = ["/static/style.css", "/static/app.js", "/static/theme.js", "/static/icon-192.png",
  "/static/fonts/onest-cyrillic-400-normal.woff2", "/static/fonts/onest-cyrillic-600-normal.woff2",
  "/static/fonts/unbounded-cyrillic-700-normal.woff2"];
self.addEventListener("install", e => e.waitUntil(caches.open(CACHE).then(c => c.addAll(ASSETS)).then(() => self.skipWaiting())));
self.addEventListener("activate", e => e.waitUntil(caches.keys().then(keys =>
  Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k)))).then(() => self.clients.claim())));
self.addEventListener("fetch", e => {
  const url = new URL(e.request.url);
  if (e.request.method === "GET" && url.pathname.startsWith("/static/")) {
    e.respondWith(caches.match(e.request).then(r => r || fetch(e.request).then(resp => {
      const copy = resp.clone(); caches.open(CACHE).then(c => c.put(e.request, copy)); return resp; })));
  }
});
