const CACHE_NAME = "surpluslink-mysuru-v3";
const SW_BASE_PATH = new URL("./", self.location.href).pathname;
const OFFLINE_PATH = new URL("./offline.html", self.location.href).pathname;
const PRECACHE_ASSETS = [
  OFFLINE_PATH,
  new URL("./pwa.html", self.location.href).pathname,
  new URL("./manifest.webmanifest", self.location.href).pathname,
  new URL("./icons/pwa-192x192.png", self.location.href).pathname,
  new URL("./icons/pwa-512x512.png", self.location.href).pathname,
  new URL("./icons/apple-touch-icon.png", self.location.href).pathname
];

const BYPASS_SEGMENTS = [
  "/_stcore/",
  "/api/",
  "/media/",
  "/component/",
  "/static/js/",
  "/static/css/",
  "/static/media/"
];

const INLINE_OFFLINE_HTML = `<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>SurplusLink Mysuru — Offline</title>
  <style>
    body { margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center; padding: 20px; background: #F8FAFC; color: #111827; font-family: system-ui, -apple-system, sans-serif; }
    .card { max-width: 420px; width: 100%; background: #FFF; border: 1px solid #CBD5E1; border-radius: 14px; padding: 24px; }
    h1 { margin: 0 0 8px; font-size: 20px; }
    p { margin: 0 0 16px; font-size: 14px; color: #475569; line-height: 1.5; }
    .btn { display: block; width: 100%; padding: 12px; border: 0; border-radius: 9px; background: #059669; color: #FFF; font-weight: 600; font-size: 14px; text-align: center; text-decoration: none; cursor: pointer; }
  </style>
</head>
<body>
  <main class="card">
    <h1>Connection timed out or offline</h1>
    <p>SurplusLink Mysuru could not reach the server. Check your mobile connection and retry.</p>
    <a class="btn" href="/">Retry SurplusLink</a>
  </main>
</body>
</html>`;

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) =>
      Promise.allSettled(
        PRECACHE_ASSETS.map((assetUrl) =>
          cache.add(new Request(assetUrl, { cache: "reload" }))
        )
      )
    )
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

self.addEventListener("message", (event) => {
  if (event.data && event.data.type === "SKIP_WAITING") {
    self.skipWaiting();
  }
});

function fetchWithTimeout(request, timeoutMs) {
  if (typeof AbortController === "undefined") {
    return fetch(request);
  }
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  return fetch(request, { signal: controller.signal }).finally(() => clearTimeout(timer));
}

async function offlineFallbackResponse() {
  const cached = await caches.match(OFFLINE_PATH);
  if (cached) {
    return cached;
  }
  return new Response(INLINE_OFFLINE_HTML, {
    status: 503,
    headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store" }
  });
}

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") {
    return;
  }

  let url;
  try {
    url = new URL(req.url);
  } catch (_err) {
    return;
  }

  // Never intercept cross-origin requests (OSM tiles, OSRM, OpenRouter, fonts) or WebSockets
  if (!url.protocol.startsWith("http") || url.origin !== self.location.origin) {
    return;
  }
  if (req.headers.get("upgrade") === "websocket") {
    return;
  }

  // Strictly bypass Streamlit internal endpoints, API calls, and runtime bundles regardless of mount prefix
  if (
    url.pathname.endsWith("/_stcore") ||
    url.pathname.endsWith("/sw.js") ||
    url.pathname.endsWith("/healthz") ||
    url.pathname.endsWith("/stream") ||
    BYPASS_SEGMENTS.some((seg) => url.pathname.includes(seg))
  ) {
    return;
  }

  // Network-first for installer/manifest/offline static pages so updates land immediately
  if (
    (url.pathname.startsWith(SW_BASE_PATH) || url.pathname.includes("/app/static/")) &&
    (url.pathname.endsWith(".html") || url.pathname.endsWith(".webmanifest"))
  ) {
    event.respondWith(
      fetchWithTimeout(req, 5000)
        .then((resp) => {
          if (resp && resp.status === 200) {
            const copy = resp.clone();
            caches.open(CACHE_NAME).then((cache) => cache.put(req, copy));
          }
          return resp;
        })
        .catch(() => caches.match(req).then((cached) => cached || offlineFallbackResponse()))
    );
    return;
  }

  // Cache-first for static PWA icon assets
  if (
    url.pathname.startsWith(SW_BASE_PATH) ||
    url.pathname.includes("/app/static/") ||
    url.pathname.includes("/static/icons/")
  ) {
    event.respondWith(
      caches.match(req).then((cached) => {
        if (cached) return cached;
        return fetchWithTimeout(req, 6000).then((resp) => {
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

  // Bounded network-first for page navigations — never hang indefinitely or cache dynamic HTML
  if (req.mode === "navigate") {
    event.respondWith(
      fetchWithTimeout(req, 8000).catch(() => offlineFallbackResponse())
    );
  }
});
