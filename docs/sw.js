// Keeps the last loaded overview available without internet.
// Network first: the cache is used only when the network fails, so an online
// visitor always gets the current page and data. Archived runs are not stored.
const CACHE = "prehled-trhu-v1";
const FILES = [
  "./",
  "manifest.json",
  "icons/icon-192.png",
  "data/latest.json",
  "data/history.json",
  "data/archive/index.json",
].map((path) => new URL(path, self.registration.scope).href);

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(FILES)));
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil((async () => {
    for (const name of await caches.keys()) {
      if (name !== CACHE) await caches.delete(name);
    }
    await self.clients.claim();
  })());
});

async function networkFirst(event, key) {
  try {
    const response = await fetch(event.request);
    if (response.ok) {
      const copy = response.clone();
      event.waitUntil(caches.open(CACHE).then((cache) => cache.put(key, copy)));
    }
    return response;
  } catch (error) {
    const cached = await caches.match(key);
    if (!cached) throw error;
    // The page reads this header to tell the reader the data is a saved copy.
    const headers = new Headers(cached.headers);
    headers.set("X-From-Cache", "1");
    return new Response(cached.body, { status: cached.status, headers });
  }
}

self.addEventListener("fetch", (event) => {
  if (event.request.method !== "GET") return;
  const url = new URL(event.request.url);
  const key = (url.origin + url.pathname).replace(/index\.html$/, "");
  if (FILES.includes(key)) event.respondWith(networkFirst(event, key));
});
