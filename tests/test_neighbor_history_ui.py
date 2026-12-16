"""Exercise the actual inline script and shared browser helper with synthetic reports."""
import json
from pathlib import Path
import subprocess

import app


KEYS = [pair * 32 for pair in ("a1", "b2", "c3", "d4", "e5", "f6")]
A, B, C, D, E, F = KEYS


def execute(client, body, **extra):
  for observer, name, peers in (
    (A, "North", [(B, 2), (C, -9), (D, 5)]), (B, "West", [(A, 4), (C, 8)]),
    (D, "South", []), (E, "East", [(F, 4), (A, 7)]),
  ):
    row = app._normalize_neighbors_snapshot(f"meshcore/TEST/{observer}/neighbors", {
      "origin": name, "origin_id": observer, "neighbors": [
        {"pubkey": peer, "snr": snr, "heard_secs_ago": 40, "status": "timeout",
         "scopes": "Coast" if peer == C else "Other"} for peer, snr in peers],
    }, 1710000301.125)
    app.neighbor_snapshots[observer] = row
  fixture = {"html": client.get("/neighbors").text, "shared": client.get("/static/live-ui.js").text,
             "keys": KEYS, "topology": app._build_neighbors_topology(), **extra}
  harness = Path(__file__).with_name("live_ui_harness.cjs")
  source = harness.read_text()
  anchor = "if (mode === 'burst' || mode === 'hidden') {"
  assert source.count(anchor) == 1
  setup = source.split(anchor)[0] + r"""
const [A, B, C, D, E, F] = fixture.keys;
const el = id => document.getElementById(id);
const fire = (node, type, event = {}) => {
  assert.ok(node.events.has(type), `missing ${type} handler`);
  node.events.get(type)({target:node, preventDefault(){}, ...event}); advance(250);
};
const click = id => fire(el(id), 'click');
const text = n => [n.textContent, ...n.children.map(text)].join(' ');
const detail = () => text(el('topology-detail'));
const graph = el('topology-graph');
const edges = () => graph.children.filter(n => n.tagName === 'LINE');
sockets[0].sendFrame({type:'snapshot', revision:0, broker:{connected:true}, neighbors:fixture.topology});
assert.equal(sockets[0].closed, false);
"""
  result = subprocess.run(["node", "-e", setup + body, "fixture", "surfaces"], cwd=harness.parent,
                          input=json.dumps(fixture), text=True, capture_output=True, timeout=10)
  assert result.returncode == 0, result.stdout + result.stderr


def test_directional_details_use_unfiltered_reports_not_scope_status(client):
  execute(client, r"""
run(`selectDevice('${A}')`); advance(250);
assert.match(detail(), /Heard by.*West.*East/);
assert.match(detail(), /Hears.*West/);
assert.match(detail(), /Best receiving observer.*East.*7 dB.*ago/);
assert.match(detail(), /Last RF.*MQTT source.*MQTT receipt/);
assert.equal(requests.length, 0);
const row = i => el('neighbor-table').children[i];
fire(row(0), 'click');
assert.match(detail(), /Reciprocal/);
assert.match(detail(), /Shared neighbors.*c3c3c3c3/);
fire(row(1), 'click'); assert.match(detail(), /Unknown reverse/);
fire(row(2), 'click'); assert.match(detail(), /Reverse not reported/);
assert.doesNotMatch(detail(), /outage|offline|one-way/i);
assert.equal(requests.length, 0);
""")


def test_keyboard_focus_directions_color_filter_pan_pinch_and_reset(client):
  execute(client, r"""
const node = () => graph.children.find(n => n.tagName === 'G');
assert.equal(node().tabindex, '0');
fire(node(), 'keydown', {key:'Enter'});
assert.equal(run('state.selected.key'), A);
click('graph-focus');
assert.equal(edges().length, 7);
assert.equal(edges().filter(e => e.class.includes('incoming')).length, 3);
assert.equal(edges().filter(e => e.class.includes('outgoing')).length, 2);
assert.equal(edges().filter(e => e.class.includes('dimmed')).length, 2);
assert.ok(graph.children.some(n => n.tagName === 'G' && n.class.includes('dimmed')));
const color = el('color-mode');
color.value = 'snr'; fire(color, 'change'); assert.equal(edges()[1].stroke, 'var(--bad)');
color.value = 'discovery'; fire(color, 'change'); assert.equal(edges()[1].stroke, 'var(--warn)');
color.value = 'freshness'; fire(color, 'change'); assert.equal(edges()[1].stroke, 'var(--muted)');
const scope = el('scope-filter');
assert.ok(scope.children.some(option => option.value === 'Coast'));
scope.value = 'Coast'; fire(scope, 'change');
assert.equal(edges().length, 2); assert.equal(el('neighbor-table').children.length, 2);
click('zoom-in'); const box = () => graph.viewBox.split(' ').map(Number);
assert.ok(box()[2] < 900); const left = box()[0];
fire(graph, 'keydown', {key:'ArrowRight'}); assert.ok(box()[0] > left);
graph.getBoundingClientRect = () => ({width:900,height:520,left:0,top:0});
const point = (action, id, x) => fire(graph, action, {pointerId:id,clientX:x,clientY:200,button:0});
const before = box(); point('pointerdown',1,200); point('pointermove',1,250);
assert.ok(box()[0] < before[0]); point('pointerdown',2,350); point('pointermove',2,450);
assert.ok(box()[2] < before[2]); point('pointerup',1,250); point('pointercancel',2,450);
click('graph-reset'); assert.deepEqual(box(), [0,0,900,520]);
assert.ok(!edges().some(e => e.class.includes('dimmed')));
assert.equal(requests.length, 0);
""")


def test_public_history_loads_on_demand_and_plots_real_times(client):
  execute(client, r"""
(async () => {
  assert.equal(requests.length, 0);
  click('history-load');
  assert.equal(requests[0].url, '/neighbors/history');
  assert.equal(requests[0].options.credentials, 'same-origin');
  assert.equal(requests[0].options.referrerPolicy, 'no-referrer');
  assert.equal(requests[0].options.cache, 'no-store');
  assert.equal(requests[0].options.headers, undefined);
  const respond = async (req, data) => {
    req.resolve({ok:true, json:async () => data});
    await new Promise(resolve => setImmediate(resolve));
  };
  const report = (at, neighbor_count) => ({at, observer_id:A, neighbor_id:null, kind:'report', neighbor_count});
  const link = (at, snr, kind) => ({at, observer_id:A, neighbor_id:B, kind, snr, heard_at:at-10});
  const events = [report(100, 0), report(200, 1), link(200, 2, 'added'), report(300, 1),
    {...link(300, 7.25, 'sample'), scopes:{before:['North'],after:['<img>']}},
    report(400, 0), link(400, null, 'dropped')];
  const data = {enabled:true, retention_seconds:604800, first_at:100, last_at:400,
    limit:7, storage_limit:250000, truncated:true, events};
  await respond(requests[0], data);
  assert.match(text(el('history-coverage')), /limited/i);
  const changes = text(el('history-changes'));
  assert.match(changes, /New neighbor/); assert.match(changes, /Dropped neighbor/);
  assert.match(changes, /North.*<img>/);
  assert.ok(text(el('count-trend')).includes(new Date(100000).toLocaleString()));
  assert.match(text(el('snr-trend')), /7.25 dB/);
  const all = n => [n,...n.children.flatMap(all)];
  assert.equal(all(el('snr-trend')).filter(n => n.tagName === 'CIRCLE').length, 2);
  assert.equal(all(el('count-trend')).filter(n => n.tagName === 'CIRCLE').length, 4);
  assert.ok(!all(el('history-changes')).some(n => n.tagName === 'IMG'));
  fire(el('neighbor-table').children[0], 'click');
  assert.equal(requests[1].url, `/neighbors/history?node=${A}&peer=${B}`);
  run(`selectDevice('${B}')`); advance(250);
  assert.equal(requests[2].url, `/neighbors/history?node=${B}`);
  await respond(requests[2], {enabled:false}); await respond(requests[1], data);
  assert.match(text(el('history-coverage')), /disabled/i);
  for (let n=0;n<10;n++) run('applyTopology(state.topology)');
  advance(500); assert.equal(requests.length, 3);
  click('history-load'); requests[3].reject(new Error('fixture'));
  await new Promise(resolve => setImmediate(resolve));
  assert.match(text(el('history-coverage')), /unavailable/i);
  assert.equal(edges().length, 7);
})().catch(err => {console.error(err); process.exitCode = 1;});
""")


def test_node_history_counts_own_table_even_if_last_signal_is_inbound_to_another_observer(client):
  execute(client, r"""
(async () => {
  run(`selectDevice('${A}')`); advance(250);
  click('history-load');
  const events = [{at:100,observer_id:A,neighbor_id:null,kind:'report',neighbor_count:4},
    {at:200,observer_id:B,neighbor_id:A,kind:'sample',snr:-3}];
  requests[0].resolve({ok:true,json:async () => ({enabled:true, events, retention_seconds:86400,
    first_at:100, last_at:200, storage_limit:250000})});
  await new Promise(resolve => setImmediate(resolve));
  assert.match(text(el('count-trend')), /North.*last 4/);
  assert.match(text(el('snr-trend')), /-3 dB/);
})().catch(err => {console.error(err); process.exitCode = 1;});
""")


def test_keyboard_table_selection_preserves_focus_across_updates(client):
  execute(client, r"""
Element.prototype.focus = function () { document.activeElement = this; };
const row = () => el('neighbor-table').children[1];
row().focus(); fire(row(), 'keydown', {key:'Enter'});
assert.equal(run('state.selected.key'), `${A}:${C}`);
assert.equal(document.activeElement === row(), true, 'focus should follow selected row');
advance(15000); assert.equal(document.activeElement === row(), true);
""")


def test_mobile_pair_uses_available_height_without_overriding_manual_zoom(client):
  execute(client, r"""
graph.getBoundingClientRect = () => ({width:310,height:400,left:0,top:0});
run(`applyTopology({observers: state.topology.observers.slice(0,2),
  devices:state.topology.devices, links:state.topology.links.filter(x =>
    [state.topology.observers[0].observer_id,state.topology.observers[1].observer_id].includes(x.neighbor_id) &&
    [state.topology.observers[0].observer_id,state.topology.observers[1].observer_id].includes(x.observer_id)),stats:{}})`);
advance(300);
const box = () => (graph.viewBox || '0 0 900 520').split(' ').map(Number);
assert.ok(box()[2] <= 320, 'two nodes should not be shrunk to fit the full 900-unit canvas');
const fit = box()[2]; click('zoom-in'); const manual = box()[2];
assert.ok(manual < fit);
fire(el('color-mode'), 'change'); assert.equal(box()[2], manual);
click('graph-reset'); assert.equal(box()[2], fit);
""")
