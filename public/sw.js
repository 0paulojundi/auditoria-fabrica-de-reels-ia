/* Service worker: app instalavel, funciona offline (ultima tela vista) e recebe notificacoes push. */
const VERSAO = 'auditoria-v7';
const ESTATICOS = ['/css/app.css', '/js/app.js', '/js/charts.js', '/offline.html', '/icons/icon-192.png',
  '/fonts/inter-500-normal.woff2', '/fonts/inter-700-normal.woff2', '/fonts/Fredoka.ttf'];

self.addEventListener('install', (e) => {
  e.waitUntil(caches.open(VERSAO).then((c) => c.addAll(ESTATICOS)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', (e) => {
  e.waitUntil(caches.keys().then((ks) => Promise.all(ks.filter((k) => k !== VERSAO).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});

self.addEventListener('fetch', (e) => {
  const req = e.request;
  const url = new URL(req.url);
  if (req.method !== 'GET' || url.origin !== location.origin || url.pathname.startsWith('/api/') || req.headers.get('X-Vivo')) return;
  if (req.mode === 'navigate') {
    // paginas: sempre da rede (dados frescos); sem internet, mostra a ultima copia ou a tela offline
    e.respondWith(fetch(req).then((r) => {
      if (r.ok) { const c = r.clone(); caches.open(VERSAO).then((cache) => cache.put(req, c)); }
      return r;
    }).catch(() => caches.match(req).then((r) => r || caches.match('/offline.html'))));
    return;
  }
  e.respondWith(caches.match(req).then((r) => r || fetch(req).then((resp) => {
    if (resp.ok && /\.(css|js|woff2|ttf|png|svg)$/.test(url.pathname)) {
      const c = resp.clone(); caches.open(VERSAO).then((cache) => cache.put(req, c));
    }
    return resp;
  })));
});

self.addEventListener('push', (e) => {
  let d = {};
  try { d = e.data.json(); } catch (_) { d = { title: 'Auditoria', body: e.data && e.data.text() }; }
  e.waitUntil(self.registration.showNotification(d.title || 'Auditoria', {
    body: d.body || '', icon: '/icons/icon-192.png', badge: '/icons/badge-96.png',
    data: { url: d.url || '/avisos' }, tag: (d.title || '') + (d.body || ''), renotify: false,
  }));
});

self.addEventListener('notificationclick', (e) => {
  e.notification.close();
  const alvo = e.notification.data && e.notification.data.url || '/';
  e.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then((cs) => {
    for (const c of cs) { if ('focus' in c) { c.navigate(alvo); return c.focus(); } }
    return self.clients.openWindow(alvo);
  }));
});
