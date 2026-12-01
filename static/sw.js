const CACHE_NAME = "surpluslink-mysuru-v1";
const PRECACHE_ASSETS = [
  "/app/static/offline.html",
  "/app/static/manifest.webmanifest",
  "/app/static/icons/pwa-192x192.png",
  "/app/static/icons/pwa-512x512.png",
  "/app/static/icons/apple-touch-icon.png"
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(PRECACHE_ASSETS))
  );
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(
        keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k))
      )
    )
  );
  self.clients.claim();
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") {
    return;
  }

  const url = new URL(req.url);

  // Serve cached static PWA assets first, falling back to network
  if (url.pathname.startsWith("/app/static/")) {
    event.respondWith(
      caches.match(req).then((cached) => {
        if (cached) return cached;
        return fetch(req).then((resp) => {
          if (resp && resp.status === 200) {
            const copy = resp.clone();
            caches.open(CACHE_NAME).then((cache) => cache.put(req, copy));
          }
          return resp;
        });
      })
    );
    return;
  }

  // Network-first for Streamlit navigation, falling back to branded offline page
  if (req.mode === "navigate") {
    event.respondWith(
      fetch(req).catch(() => caches.match("/app/static/offline.html"))
    );
  }
});
