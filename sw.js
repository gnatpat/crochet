// Keeps the app working without signal. The network always wins when it answers,
// so a deploy shows up on the next load; the saved copy is only for when it
// doesn't. Attached files are saved by attachments.js, not here.
const CACHE = 'crochet-app';
const SHELL = ['./', 'lib.js', 'convert-prompt.js', 'attachments.js'];
const PATIENCE_MS = 4000;

self.addEventListener('install', (e) => {
  self.skipWaiting();
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)));
});
self.addEventListener('activate', (e) => e.waitUntil(self.clients.claim()));

self.addEventListener('fetch', (e) => {
  const scope = self.registration.scope;
  const url = new URL(e.request.url);
  if (e.request.method !== 'GET' || !url.href.startsWith(scope)) return;
  const path = url.pathname.slice(new URL(scope).pathname.length);
  if (path.startsWith('api/') || path.startsWith('mcp/')) return;
  // Its folder is named by version, so a saved copy is never out of date.
  if (path.startsWith('vendor/')) e.respondWith(savedFirst(e.request));
  // The query can hold a sync key (a shared link), so it isn't part of what's saved.
  else e.respondWith(networkFirst(e, url.origin + url.pathname));
});

async function savedFirst(request) {
  const cache = await caches.open(CACHE);
  const saved = await cache.match(request.url);
  if (saved) return saved;
  const res = await fetch(request);
  if (res.status === 200) await cache.put(request.url, res.clone());
  return res;
}

async function networkFirst(e, key) {
  const cache = await caches.open(CACHE);
  const network = fetch(e.request).then(async (res) => {
    if (res.status === 200) await cache.put(key, res.clone());
    return res;
  });
  e.waitUntil(network.catch(() => {}));
  const saved = await cache.match(key);
  if (!saved) return network;
  const patience = new Promise(resolve => setTimeout(resolve, PATIENCE_MS, saved));
  return Promise.race([network.catch(() => saved), patience]);
}
