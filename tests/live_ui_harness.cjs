const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const root = path.resolve(__dirname, '..');
let clock = 0;
let sequence = 0;
const timers = new Map();
const listeners = new Map();
function listen(name, fn) {
  if (!listeners.has(name)) listeners.set(name, new Set());
  listeners.get(name).add(fn);
}
function emit(name, event = {}) { listeners.get(name)?.forEach(fn => fn(event)); }
const sockets = [];
const requests = [];
function fetch(url, options) {
  return new Promise((resolve, reject) => {
    const request = {url, options, resolve, reject};
    requests.push(request);
    options.signal?.addEventListener('abort', () => {
      if (!request.allowLateResponse) reject(new Error('aborted'));
    });
  });
}
class WebSocket {
  constructor(url) { this.url = url; this.listeners = {}; this.closed = false; sockets.push(this); }
  addEventListener(name, fn) { this.listeners[name] = fn; }
  emit(name, event = {}) { this.listeners[name]?.(event); }
  sendFrame(data) { this.emit('message', {data: JSON.stringify(data)}); }
  close() { this.closed = true; }
}
class Element {
  constructor(tag = 'div') {
    this.tagName = tag.toUpperCase(); this.children = []; this.dataset = {};
    this.value = ''; this.checked = false; this.textContent = ''; this.style = {};
    this.parentNode = null; this.events = new Map(); this.classes = new Set();
    this.classList = { add: x => this.classes.add(x), toggle: (x, yes) => yes ? this.classes.add(x) : this.classes.delete(x) };
  }
  set textContent(value) { this.innerHTML = ''; this.text = String(value); }
  get textContent() { return this.children.length ? this.children.map(el => el.textContent).join('') : this.text; }
  set innerHTML(value) { this.html = value; this.text = ''; this.children.forEach(x => x.parentNode = null); this.children = []; }
  get innerHTML() { return this.html || ''; }
  get firstChild() { return this.children[0] || null; }
  get nextSibling() { if (!this.parentNode) return null; return this.parentNode.children[this.parentNode.children.indexOf(this) + 1] || null; }
  addEventListener(name, fn) { this.events.set(name, fn); }
  append(...children) {
    for (const child of children) {
      this.appendChild(typeof child === 'string' ? Object.assign(new Element('#text'), {textContent: child}) : child);
    }
  }
  replaceChildren(...children) { this.innerHTML = ''; this.append(...children); }
  appendChild(el) { return this.insertBefore(el, null); }
  insertBefore(el, before) {
    if (el === before) return el;
    el.remove(); const index = before ? this.children.indexOf(before) : this.children.length;
    this.children.splice(index, 0, el); el.parentNode = this; return el;
  }
  remove() { if (this.parentNode) { const p = this.parentNode; p.children.splice(p.children.indexOf(this), 1); this.parentNode = null; } }
  removeChild(el) { el.remove(); }
  setAttribute(name, value) { this[name] = value; }
  getAttribute(name) { return this[name]; }
  removeAttribute(name) { delete this[name]; }
}
const elements = new Map();
const document = {
  hidden: false, documentElement: new Element('html'),
  getElementById(id) { if (!elements.has(id)) elements.set(id, new Element(id === 'node-table' ? 'tbody' : 'div')); return elements.get(id); },
  createElement(tag) { return new Element(tag); },
  createElementNS(ns, tag) { return new Element(tag); },
  addEventListener: listen,
  removeEventListener(name, fn) { listeners.get(name)?.delete(fn); },
};
const sandbox = { console, document, performance: { now: () => clock }, Date, Map, Set,
  WebSocket, fetch, AbortController, location: { protocol: 'https:', host: 'fixture.invalid:8443', search: '?token=not-for-sockets' },
  localStorage: { getItem: () => null, setItem() {} },
  setTimeout(fn, delay) { const id = ++sequence; timers.set(id, { fn, due: clock + Math.max(0, delay) }); return id; },
  clearTimeout(id) { timers.delete(id); },
  setInterval(fn, ms) { const id = ++sequence; timers.set(id, { fn, due: clock + ms, ms }); return id; },
  clearInterval(id) { timers.delete(id); },
  addEventListener: listen, removeEventListener(name, fn) { listeners.get(name)?.delete(fn); },
};
document.getElementById('status-filter').value = 'all';
sandbox.window = sandbox;
const context = vm.createContext(sandbox);
const mode = process.argv[2];
const fixture = ['stream', 'analyzer', 'surfaces'].includes(mode) ? JSON.parse(fs.readFileSync(0, 'utf8')) : null;
const shared = fixture?.shared ?? fs.readFileSync(path.join(root, 'backend/static/live-ui.js'), 'utf8');
if (mode === 'analyzer' || mode === 'surfaces') {
  document.documentElement.dataset.analyzer = fixture.html.match(/data-analyzer="([^"]*)"/)[1];
  document.documentElement.dataset.nodeBase = fixture.html.match(/data-node-base="([^"]*)"/)[1];
  document.documentElement.dataset.packetBase = fixture.trafficHtml?.match(/data-packet-base="([^"]*)"/)[1];
}
vm.runInContext(shared, context);
const html = fixture?.html ?? fs.readFileSync(path.join(root, 'backend/static/index.html'), 'utf8');
const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)];
assert.equal(scripts.length, 1);
let script = scripts[0][1];
if (!fixture) {
  assert.equal((script.match(/      init\(\);/g) || []).length, 1);
  script = script.replace('      init();', '      /* Network startup omitted by fixture. */');
}
vm.runInContext(script, context);
const run = code => vm.runInContext(code, context);
function advance(ms) {
  const end = clock + ms;
  for (;;) {
    const next = [...timers].filter(([, t]) => t.due <= end).sort((a, b) => a[1].due - b[1].due)[0];
    if (!next) break;
    clock = next[1].due;
    if (next[1].ms) next[1].due += next[1].ms;
    else timers.delete(next[0]);
    next[1].fn();
  }
  clock = end;
}
function visibility(hidden) { document.hidden = hidden; emit('visibilitychange'); }
function instrument(keepNodes = false) {
  run('globalThis.paints={nodes:0,stats:0,detail:0,broker:0,brokerDetail:0,sys:0};');
  for (const [fn, key] of [['renderNodes','nodes'],['renderStats','stats'],['renderNodeDetail','detail'],['renderBroker','broker'],['renderBrokerDetail','brokerDetail'],['renderSys','sys']]) {
    if (keepNodes && fn === 'renderNodes') continue;
    run(`${fn}=()=>{paints.${key}++};`);
  }
}

if (mode === 'burst' || mode === 'hidden') {
  instrument();
  run('applySnapshot({nodes:[],broker:{connected:true},stats:{messages_total:0}})'); advance(1000);
  run('Object.keys(paints).forEach(k=>paints[k]=0)');
  if (mode === 'hidden') visibility(true);
  run('for(let i=1;i<=1000;i++) applyNodeUpdate({node_id:"n"+(i%25),name:"Node "+i,last_seen:i},{messages_total:i})');
  assert.equal(run('state.stats.messages_total'), 1000);
  assert.equal(run('state.nodes.size'), 25);
  if (mode === 'hidden') {
    advance(60000); assert.equal(run('paints.nodes'), 0, 'hidden tabs must not replay paints');
    visibility(false); advance(250);
    assert.equal(run('paints.nodes'), 1, 'resume should paint latest state once');
  } else {
    advance(1000);
    assert.ok(run('paints.nodes') >= 1 && run('paints.nodes') <= 4, '1000 updates should use at most four node paints');
  }
  assert.equal(run('paints.broker'), 0, 'node updates must not rebuild broker panel');
  assert.equal(run('paints.brokerDetail'), 0);
  assert.equal(run('paints.sys'), 0);
  console.log(JSON.stringify({mode, processed:run('state.stats.messages_total'), paints:run('paints')}));
} else if (mode === 'cadence') {
  instrument();
  run('applySnapshot({nodes:[],broker:{connected:true},stats:{messages_total:0}})'); advance(1000);
  run('globalThis.paintTimes=[];renderNodes=()=>{paintTimes.push(performance.now())};');
  for (let i=1;i<=1000;i++) {
    run(`applyNodeUpdate({node_id:"n",name:"Node",last_seen:${i}},{messages_total:${i}})`);
    advance(1);
  }
  advance(250);
  const times = run('paintTimes');
  assert.ok(times.length > 1 && times.length <= 5);
  for (let i=1;i<times.length;i++) assert.ok(times[i]-times[i-1]>=250, 'successive paints must be 250ms apart');
  assert.equal(run('state.stats.messages_total'), 1000);
  console.log(JSON.stringify({mode, processed:1000, paintTimes:times}));
} else if (mode === 'emoji') {
  const table = elements.get('node-table');
  const show = name => {
    run(`applyNodeUpdate({node_id:"abc",name:${JSON.stringify(name)},last_seen:Date.now()/1000})`);
    advance(250);
    assert.equal(run('state.nodes.get("abc").name'), name);
    return table.firstChild.children[1];
  };
  for (const prefix of ['🇺🇸', '📡', '🛰️', '👩🏽‍🚀', '🇨🇦📻', '1️⃣']) {
    const name = prefix + '<North & West>';
    const cell = show(name);
    assert.equal(cell.firstChild?.textContent, prefix, 'keep the complete leading emoji together');
    assert.equal(cell.firstChild.className, 'node-emoji');
    assert.equal(cell.textContent, name);
    assert.equal(cell.title, 'abc');
    const icon = cell.firstChild;
    assert.equal(show(name).firstChild, icon, 'refresh must reuse unchanged labels');
  }
  for (const name of ['🇺🇸 North', '📡', 'North📡Side', '1234', 'Plain']) {
    const cell = show(name);
    assert.equal(cell.firstChild, null, 'no added gap for plain, already spaced or emoji-only names');
    assert.equal(cell.textContent, name);
  }
} else if (mode === 'stable') {
  instrument(true);
  run('applySnapshot({broker:{},nodes:[{node_id:"z",name:"Zulu",last_seen:Date.now()/1000},{node_id:"a",name:"Alpha",last_seen:Date.now()/1000-1}]})'); advance(1000);
  const table = elements.get('node-table');
  assert.equal(table.children[0].children[1].textContent, 'Alpha', 'default sort must be stable by name');
  const alpha = table.children[0];
  run('applyNodeUpdate({node_id:"z",name:"Zulu",last_seen:Date.now()/1000+1},{messages_total:1})'); advance(250);
  assert.equal(table.children[0], alpha, 'unchanged rows must retain DOM identity');
  assert.equal(table.children[0].children[1].textContent, 'Alpha');
  elements.get('node-sort').value = 'recent'; run('renderNodes()');
  assert.equal(table.children[0].children[1].textContent, 'Zulu', 'recent-first must remain available');
  console.log(JSON.stringify({mode, stableRows:true, recentSort:true}));
} else if (mode === 'surfaces') {
  const {page, key, expected, snapshot} = fixture;
  const links = (node) => node.tagName === 'A' ? [node] : node.children.flatMap(links);
  const check = (id, keys) => assert.deepEqual(links(elements.get(id)).map(a => a.href),
    expected ? keys.map(k => expected + k.toLowerCase()) : []);
  if (page === 'traffic') run('renderCharts = () => {}');
  sockets[0].sendFrame({type:'snapshot',revision:0,broker:{connected:true},...snapshot});
  assert.equal(sockets[0].closed, false);
  if (page === 'traffic') {
    check('talkers-list',[key]);
    const prior = links(elements.get('talkers-list'))[0];
    if (expected) assert.equal(prior.textContent,snapshot.traffic.top_talkers[0].name);
    snapshot.traffic.top_talkers[0].name = 'New label';
    sockets[0].sendFrame({type:'traffic_update',base:0,revision:1,traffic:snapshot.traffic,
      events:[{ts:1710000302,route:'direct',payload:'message'}]});
    advance(250);
    check('talkers-list',[key]);
    if (expected) {
      assert.equal(prior,links(elements.get('talkers-list'))[0]);
      assert.equal(prior.textContent,'New label');
    }
  } else {
    const peer = snapshot.neighbors.links[0].neighbor_id;
    check('neighbor-table',[key,peer]);
    elements.get('neighbor-table').firstChild.events.get('click')();
    advance(250);
    check('topology-detail',[key,peer]);
    run(`selectDevice('${peer}')`);
    advance(250);
    check('topology-detail',[peer]);
    if (expected) {
      let stopped = false;
      links(elements.get('neighbor-table'))[0].events.get('click')({stopPropagation(){stopped=true;}});
      assert.ok(stopped);
      assert.equal(run('state.selected.key'),peer);
    }
  }
  assert.equal(requests.length,0);
} else if (mode === 'analyzer') {
  const {key, expected} = fixture;
  const label = '<img src=x onerror=fail()>';
  const digest = '0123456789ABCDEF';
  const packet = sandbox.DashboardUI.packetLink(digest, label);
  const href = expected.startsWith('/') ? 'https://example.org/site/?tab=Packets&hash=0123456789abcdef&analyze=1'
    : 'https://example.org/site/#/packets/0123456789abcdef';
  if (expected) {
    assert.equal(packet.href, href);
    assert.equal(packet.rel, 'noopener noreferrer');
    assert.equal(packet.textContent, label);
    assert.equal(packet.target, '_blank');
  } else assert.equal(packet, null);
  for (const bad of [key, digest + '?', null, '00', 'a'.repeat(15), 'z'.repeat(16)]) {
    assert.equal(sandbox.DashboardUI.packetLink(bad, label), null);
  }
  const link = sandbox.DashboardUI.nodeLink(key.toUpperCase(), label);
  if (expected) {
    assert.equal(link.tagName, 'A');
    assert.equal(link.href, expected + key);
    assert.equal(link.textContent, label);
    assert.equal(link.target, '_blank');
    assert.equal(link.rel, 'noopener noreferrer');
    assert.ok(!link.href.includes('token='));
  } else assert.equal(link, null);
  for (const bad of ['', null, key.slice(0, 8), key + '0', key + '\n', 'g'.repeat(64), 'topic:' + key]) {
    assert.equal(sandbox.DashboardUI.nodeLink(bad, label), null);
  }
  sockets[0].sendFrame({type:'snapshot',revision:0,broker:{connected:true},sys_topics:{},
    stats:{messages_total:1},nodes:[{node_id:key,name:label,last_seen:Date.now()/1000}]});
  const row = document.getElementById('node-table').firstChild;
  const cell = row.children[1];
  const detail = () => document.getElementById('node-key').firstChild;
  assert.equal(cell.firstChild, null, 'names select a row and never navigate');
  assert.equal(cell.textContent, label);
  assert.equal(run('selectedNodeId'), null);
  assert.equal(detail(), null);
  row.events.get('click')();
  assert.equal(run('selectedNodeId'), key);
  assert.match(document.getElementById('node-detail').innerHTML, /Not reported/);
  if (expected) {
    assert.equal(detail().href, expected + key);
    assert.equal(detail().rel, 'noopener noreferrer');
    assert.equal(detail().target, '_blank');
  } else assert.equal(detail(), null);
  sockets[0].sendFrame({type:'node_update',base:0,revision:1,node:{node_id:key,name:'Renamed',role:'repeater',role_source:'signed_advert'}});
  advance(250);
  assert.equal(document.getElementById('node-table').firstChild, row);
  assert.equal(cell.firstChild, null);
  assert.equal(cell.textContent, 'Renamed');
  assert.match(document.getElementById('node-detail').innerHTML, /Signed advert/);
  if (expected) assert.equal(detail().href, expected + key);
  assert.equal(requests.length, 0);
} else if (mode === 'stream') {
  require('./stream_ui_checks.cjs')({ fixture, sockets, timers, emit, run, advance, visibility,
    requests, element: document.getElementById }).catch(error => {
      console.error(error);
      process.exitCode = 1;
    });
} else { throw new Error('Unknown mode'); }
