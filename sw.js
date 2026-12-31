// Keeps the app working without signal. The network always wins when it answers,
// so a deploy shows up on the next load; the saved copy is only for when it
// doesn't, or when a sign-in has run out: counting goes on, and syncs once signed
// in again. Attached files are saved by attachments.js, not here.
const CACHE = 'crochet-app';
const SHELL = ['./', 'lib.js', 'convert-prompt.js', 'attachments.js'];
const PATIENCE_MS = 4000;
// Read by index.html: whoever was here has signed out, so put their patterns away.
const SIGNED_OUT = 'crochet-signed-out';
const NEVER_SAVED = /^(api\/|mcp|account|allow|login|join\/|\.well-known\/)/;

self.addEventListener('install', (e) => {
  self.skipWaiting();
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)));
});
self.addEventListener('activate', (e) => e.waitUntil(self.clients.claim()));

let leaving = Promise.resolve();
async function signOut(form) {
  // One that can't be read counts too: it only means the next sync brings it all back.
  const action = await form.then(f => f.get('do'), () => 'sign-out');
  if (action !== 'sign-out') return;
  await caches.open(SIGNED_OUT);
  await Promise.all([caches.delete(CACHE), caches.delete('crochet-files')]);
}

self.addEventListener('fetch', (e) => {
  const scope = self.registration.scope;
  const url = new URL(e.request.url);
  if (!url.href.startsWith(scope)) return;
  const path = url.pathname.slice(new URL(scope).pathname.length);
  if (e.request.method === 'POST' && path === 'account') {
    leaving = signOut(e.request.clone().formData());
    e.waitUntil(leaving);
  }
  if (e.request.method !== 'GET' || NEVER_SAVED.test(path)) return;
  // Its folder is named by version, so a saved copy is never out of date.
  if (path.startsWith('vendor/')) e.respondWith(savedFirst(e.request));
  // The query makes no difference to the page, so it isn't part of what's saved.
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
  await leaving;
  const cache = await caches.open(CACHE);
  const network = fetch(e.request).then(async (res) => {
    if (res.status === 200) await cache.put(key, res.clone());
    return res;
  });
  e.waitUntil(network.catch(() => {}));
  const saved = await cache.match(key);
  if (!saved) return network;
  const patience = new Promise(resolve => setTimeout(resolve, PATIENCE_MS, saved));
  return Promise.race([network.then(res => res.status === 401 ? saved : res, () => saved), patience]);
}
