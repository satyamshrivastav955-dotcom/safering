// Keeps a copy of the app's own files, so it opens at once and can say when it is offline.
// Calls are never stored: anything under /api always goes to the server.
const CACHE = "safering-1";
const FILES = [
  "/family", "/practice", "/static/theme.css", "/static/family.css", "/static/family.js",
  "/static/ui.js", "/static/icons.svg", "/static/icon.svg", "/static/icon-192.png",
];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(FILES)));
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((names) => Promise.all(names.filter((n) => n !== CACHE).map((n) => caches.delete(n))))
      .then(() => self.clients.claim()),
  );
});

self.addEventListener("fetch", (event) => {
  const { pathname, origin } = new URL(event.request.url);
  if (event.request.method !== "GET" || origin !== location.origin || !FILES.includes(pathname)) return;
  // The newest version wins. The copy is only for when there is no connection.
  event.respondWith(
    fetch(event.request)
      .then((response) => {
        if (response.ok) {
          const copy = response.clone();
          event.waitUntil(caches.open(CACHE).then((cache) => cache.put(pathname, copy)));
        }
        return response;
      })
      .catch(async () => (await caches.match(pathname)) ?? Response.error()),
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  event.waitUntil(
    self.clients.matchAll({ type: "window" }).then((windows) => {
      const open = windows.find((client) => new URL(client.url).pathname === "/family");
      return open ? open.focus() : self.clients.openWindow("/family");
    }),
  );
});
