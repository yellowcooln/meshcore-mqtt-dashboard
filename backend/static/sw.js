// /sw.js supplies the enabled paths and one self-contained, static offline page.
// No Cache Storage or shell assets: even an older worker always uses the live site.
self.addEventListener('install', event => event.waitUntil(self.skipWaiting()));
self.addEventListener('activate', event => event.waitUntil(self.clients.claim()));

self.addEventListener('fetch', event => {
  const request = event.request;
  if (request.method !== 'GET' || request.mode !== 'navigate' || request.destination !== 'document') return;
  if (!pages.some(path => request.url === self.location.origin + path)) return;
  if (request.headers.has('Authorization') || request.headers.has('X-Dashboard-Token')) return;

  // Preserve every HTTP response, including auth failures and disabled pages.
  event.respondWith(fetch(request, { cache: 'no-store' }).catch(() => new Response(offline, {
    headers: {
      'Content-Type': 'text/html; charset=utf-8',
      'Cache-Control': 'no-store',
      'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'",
    },
  })));
});
