/* KORA EATS service worker.
 *
 * What is cached (and what is NOT) matters for privacy:
 *  - App shell + static files ............ cached, so the app opens instantly and works offline.
 *  - PUBLIC catalog API (menus, vendors) .. network first, falls back to the last copy when offline.
 *  - EVERYTHING ELSE under /api/ .......... never cached (cart, orders, payments, profile, notifications,
 *                                           admin, rider...). Private data must not sit in a shared cache.
 *  - Map tiles ............................ never cached (OpenStreetMap tile usage policy).
 */
const VERSION = "v5";
const SHELL_CACHE = `kora-eats-shell-${VERSION}`;
const RUNTIME_CACHE = `kora-eats-runtime-${VERSION}`;
const API_CACHE = `kora-eats-api-${VERSION}`;
const SHELL = ["/", "/offline.html", "/js/offline.js", "/css/styles.css", "/css/app.css", "/js/ui.js", "/js/app.js", "/js/cart.js", "/js/notifs.js", "/js/pwa.js",
  "/icons/icon-192.png", "/icons/favicon-64.png", "/manifest.webmanifest"];
// The only API responses that may be stored: public, identical for everyone.
const PUBLIC_API = [/^\/api\/home$/, /^\/api\/categories$/, /^\/api\/vendors(\/\d+)?$/, /^\/api\/menu-items$/,
  /^\/api\/taxonomy$/, /^\/api\/vendor-requirements$/, /^\/api\/ai\/options$/];   // same for everyone: safe to keep for offline use

/** Decides how to handle a request. Pure function (also unit-tested from Node). */
function classify(url, method, mode, sameOrigin) {
  if (method !== "GET") return "network-only";
  if (url.hostname.endsWith("tile.openstreetmap.org")) return "network-only";
  if (!sameOrigin) return /(jsdelivr|googleapis|gstatic|cdnjs)/.test(url.hostname) ? "stale-while-revalidate" : "network-only";
  if (url.pathname.startsWith("/api/")) return PUBLIC_API.some((re) => re.test(url.pathname)) ? "network-first-api" : "network-only";
  if (url.pathname.startsWith("/uploads/") || /\.(png|jpg|jpeg|webp|svg|webmanifest|woff2?)$/.test(url.pathname)) return "stale-while-revalidate";
  if (/\.(css|js)$/.test(url.pathname)) return "network-first-static";   // code changes must reach users without a hard refresh
  if (mode === "navigate") return "network-first-page";
  return "network-only";
}

if (typeof self !== "undefined" && self.addEventListener) {
  self.addEventListener("install", (e) => {
    e.waitUntil(caches.open(SHELL_CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
  });

  self.addEventListener("activate", (e) => {
    e.waitUntil(caches.keys().then((keys) => Promise.all(keys.filter((k) => ![SHELL_CACHE, RUNTIME_CACHE, API_CACHE].includes(k)).map((k) => caches.delete(k))))
      .then(() => self.clients.claim()));
  });

  const putCopy = (cacheName, req, res) => { if (res && res.ok) { const copy = res.clone(); caches.open(cacheName).then((c) => c.put(req, copy)); } return res; };

  self.addEventListener("fetch", (e) => {
    const req = e.request, url = new URL(req.url);
    const kind = classify(url, req.method, req.mode, url.origin === self.location.origin);
    if (kind === "network-only") return;                       // let the browser handle it normally

    if (kind === "stale-while-revalidate") {
      e.respondWith(caches.open(RUNTIME_CACHE).then(async (cache) => {
        const cached = await cache.match(req);
        const fresh = fetch(req).then((res) => { if (res && (res.ok || res.type === "opaque")) cache.put(req, res.clone()); return res; }).catch(() => cached);
        return cached || fresh;
      }));
    } else if (kind === "network-first-static") {
      e.respondWith(fetch(req).then((res) => putCopy(RUNTIME_CACHE, req, res)).catch(async () => (await caches.match(req)) || Response.error()));
    } else if (kind === "network-first-api") {
      e.respondWith(fetch(req).then((res) => putCopy(API_CACHE, req, res)).catch(async () => {
        const hit = await caches.match(req, { cacheName: API_CACHE });
        return hit || new Response(JSON.stringify({ detail: { code: "offline", message: "You're offline." } }), { status: 503, headers: { "Content-Type": "application/json" } });
      }));
    } else if (kind === "network-first-page") {
      e.respondWith(fetch(req).then((res) => putCopy(SHELL_CACHE, req, res)).catch(async () => (await caches.match(req)) || (await caches.match("/")) || caches.match("/offline.html")));
    }
  });

  // ---- Web Push
  self.addEventListener("push", (e) => {
    let data = {};
    try { data = e.data ? e.data.json() : {}; } catch (_) { data = { title: "KORA EATS", body: e.data ? e.data.text() : "" }; }
    const url = typeof data.url === "string" && data.url.startsWith("/") ? data.url : "/";
    e.waitUntil((async () => {
      // App open on screen: hand it to the page, which pops the in-app alert with the chime —
      // no duplicate OS popup. Closed/minimised: show a real system notification.
      const wins = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
      const open = wins.find((c) => c.visibilityState === "visible");
      if (open) { open.postMessage({ type: "kora-push", title: data.title || "KORA EATS", body: data.body || "", url }); return; }
      await self.registration.showNotification(data.title || "KORA EATS", {
        body: data.body || "", icon: "/icons/icon-192.png", badge: "/icons/favicon-64.png", tag: data.type || "foodapp", renotify: true,
        silent: false, vibrate: [200, 100, 200], requireInteraction: !!data.sticky,
        actions: Array.isArray(data.actions) && data.actions.length ? data.actions : [{ action: "open", title: "View" }],
        data: { url, actions_api: data.actions_api },
      });
    })());
  });

  self.addEventListener("notificationclick", (e) => {
    e.notification.close();
    const data = (e.notification && e.notification.data) || {};
    const target = new URL(data.url && String(data.url).startsWith("/") ? data.url : "/", self.location.origin).href;
    const openApp = () => self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((wins) => {
      const w = wins.find((c) => c.url.startsWith(self.location.origin));
      return w ? w.focus().then(() => w.navigate(target)) : self.clients.openWindow(target);
    });
    // Action buttons (e.g. rider "Accept"/"Decline", vendor "Accept order"): the service worker calls
    // the API itself, so it works while the phone is locked. The session cookie rides along.
    const api = e.action && data.actions_api && typeof data.actions_api === "object" ? data.actions_api[e.action] : null;
    if (api && typeof api.url === "string" && api.url.startsWith("/api/")) {
      e.waitUntil((async () => {
        let ok = false, message = "Done — opening KORA EATS.";
        try {
          const res = await fetch(api.url, { method: "POST", credentials: "include",
            headers: { "Content-Type": "application/json" }, body: api.body || "{}" });
          ok = res.ok;
          if (!res.ok) {
            try {
              const j = await res.json(), d = j && j.detail;
              message = (d && d.message) || (Array.isArray(d) && d[0] && d[0].msg) || "Couldn't complete that — open the app.";
            } catch (_) { message = "Couldn't complete that — open the app."; }
          }
        } catch (_) { ok = false; message = "No connection — open the app to try again."; }
        const wins = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
        const w = wins.find((c) => c.url.startsWith(self.location.origin));
        if (w) { await w.focus(); w.postMessage({ type: "kora-action-result", ok, message }); }
        else await self.registration.showNotification(ok ? "Done" : "Couldn't complete", { body: message, icon: "/icons/icon-192.png", tag: "kora-result", data: { url: target } });
      })());
      return;
    }
    e.waitUntil(openApp());
  });
}

if (typeof module !== "undefined") module.exports = { classify, PUBLIC_API };
