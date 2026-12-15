// Exercise the served bootstrap without requiring Chrome in CI.
const assert = require('node:assert/strict');
const vm = require('node:vm');
const source = require('node:fs').readFileSync(0, 'utf8');

function openPage(secure, standalone = false, ios = false) {
  const calls = [], listeners = {};
  let button;
  const mode = { matches: standalone, addEventListener: (type, cb) => listeners[type] = cb };
  const window = {
    isSecureContext: secure,
    matchMedia: query => {
      assert.equal(query, '(display-mode: standalone)');
      return mode;
    },
    addEventListener: (type, cb) => listeners[type] = cb,
  };
  const navigator = {
    standalone: ios,
    serviceWorker: { register: async (...args) => { calls.push(args); } },
  };
  const document = {
    querySelector: selector => {
      assert.equal(selector, '.header-actions');
      return { append: node => button = node };
    },
    createElement: tag => {
      assert.equal(tag, 'button');
      return { addEventListener: (type, cb) => listeners[type] = cb, remove: () => button = null };
    },
  };
  vm.runInNewContext(source, { window, navigator, document });
  return { calls, listeners, mode, button: () => button };
}

const insecure = openPage(false);
assert.equal(insecure.calls.length, 0);
let prompted = 0;
const event = { preventDefault() {}, async prompt() { prompted++; } };
for (const page of [insecure, openPage(true, true), openPage(true, false, true)]) {
  page.listeners.beforeinstallprompt?.(event);
  assert.ok(!page.button());
}
const page = openPage(true);
assert.equal(page.calls.length, 1);
assert.equal(page.calls[0][0], '/sw.js');
assert.equal(page.calls[0][1].updateViaCache, 'none');
assert.ok(!page.button());
page.listeners.beforeinstallprompt({ preventDefault() {} });
assert.ok(!page.button());
page.listeners.beforeinstallprompt(event);
assert.equal(page.button().id, 'pwa-install');
assert.equal(prompted, 0);
page.listeners.click();
page.listeners.click();
assert.equal(prompted, 1);
assert.ok(!page.button());
page.listeners.beforeinstallprompt(event);
page.mode.matches = true;
page.listeners.change();
assert.ok(!page.button());
page.mode.matches = false;
page.listeners.beforeinstallprompt(event);
page.listeners.appinstalled();
assert.ok(!page.button());
