// Run the public worker (including its actual fallback) with controlled browser ports.
const assert = require('node:assert/strict');
const vm = require('node:vm');
const source = require('node:fs').readFileSync(0, 'utf8');
const origin = 'https://mesh.test';
const listeners = {};
const calls = [];
let reply;
const self = {
  location: { origin },
  addEventListener: (type, cb) => listeners[type] = cb,
  skipWaiting: async () => calls.push('skipWaiting'),
  clients: { claim: async () => calls.push('claim') },
};
vm.runInNewContext(source, {
  self, URL, Response,
  get caches() { throw Error('Worker must not touch Cache Storage'); },
  fetch: async (request, options) => {
    calls.push([request.url, options.cache]);
    if (reply) return reply;
    throw TypeError('offline');
  },
});

function dispatch(path, fields = {}) {
  let response;
  const request = { url: new URL(path, origin).href, method: 'GET', mode: 'navigate',
                    destination: 'document', headers: new Headers(), ...fields };
  listeners.fetch({ request, respondWith(value) { response = value; } });
  return response;
}

async function check() {
  for (const type of ['install', 'activate']) {
    let work;
    listeners[type]({ waitUntil(value) { work = value; } });
    await work;
  }
  assert.deepEqual(calls.splice(0), ['skipWaiting', 'claim']);
  const pages = ['/', '/traffic', '/neighbors'];
  if (process.argv[2] === 'enabled') pages.push('/batteryinfo');
  else assert.equal(dispatch('/batteryinfo'), undefined);
  for (const path of ['/stats', '/health', '/snapshot', '/packets', '/traffic/packets', '/neighbors/data',
                      '/batteryinfo/data', '/beacon/node/id', '/ws', '/static/dashboard.css', '/static/live-ui.js',
                      '/manifest.webmanifest', '/sw.js', '/traffic/', '/?token=private', '/neighbors?q=1',
                      'https://external.test/traffic', 'https://user:pw@mesh.test/', '/other']) {
    assert.equal(dispatch(path), undefined, path);
  }
  for (const fields of [{ method: 'POST' }, { mode: 'cors' }, { destination: 'iframe' },
                        { headers: new Headers({ authorization: 'Bearer private' }) },
                        { headers: new Headers({ 'X-Dashboard-Token': 'private' }) }]) {
    assert.equal(dispatch('/', fields), undefined);
  }
  assert.deepEqual(calls, []);
  for (const path of pages) {
    for (const status of [200, 401, 404, 503]) {
      reply = new Response('network only', { status });
      assert.equal(await dispatch(path), reply);
      assert.deepEqual(calls.splice(0), [[origin + path, 'no-store']]);
    }
    reply = null;
    const offline = await dispatch(path);
    assert.deepEqual(calls.splice(0), [[origin + path, 'no-store']]);
    assert.match(offline.headers.get('Content-Type'), /^text\/html/);
    assert.equal(offline.headers.get('Cache-Control'), 'no-store');
    const html = await offline.text();
    assert.match(html, /offline/i);
    assert.match(html, /try again/i);
    assert.doesNotMatch(html, /<script|network only|src=|https?:\/\//i);
  }
}
check().catch(error => { console.error(error); process.exitCode = 1; });
