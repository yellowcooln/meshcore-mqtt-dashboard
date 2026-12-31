"""Run the rendered Traffic page, real stream and scheduler with isolated API fixtures."""
import json
from pathlib import Path
import subprocess

import app
import pytest


# Reuse the existing clock, transport and DOM doubles, not its page-specific assertions.
HARNESS = Path(__file__).with_name("live_ui_harness.cjs").read_text()
START = "const mode = process.argv[2];"
CLOCK = "function advance(ms) {"
END = "function instrument(keepNodes = false) {"
assert all(HARNESS.count(anchor) == 1 for anchor in (START, CLOCK, END))
PORTS = HARNESS[:HARNESS.index(START)] + HARNESS[HARNESS.index(CLOCK):HARNESS.index(END)]

PAGE = r"""
const {html, shared, live, traffic} = JSON.parse(fs.readFileSync(0, 'utf8'));
const el = id => document.getElementById(id);
const text = node => node.textContent + node.children.map(text).join(' ');
const links = node => node.tagName === 'A' ? [node] : node.children.flatMap(links);
const click = (node, event = {}) => node.events.get('click')?.(event);
const run = code => vm.runInContext(code, context);
for (const [, key, value] of html.matchAll(/data-([\w-]+)="([^"]*)"/g)) {
  document.documentElement.dataset[key.replace(/-(\w)/g, (_, c) => c.toUpperCase())] = value;
}
const controls = [...html.matchAll(/<button [^>]*data-seconds="(\d+)"[^>]*>/g)].map(([, seconds]) => {
  const button = new Element('button'); button.dataset.seconds = seconds; return button;
});
document.querySelectorAll = selector => {
  assert.equal(selector, '[data-seconds]'); return controls;
};
const choose = seconds => click(controls.find(b => +b.dataset.seconds === seconds));
Element.prototype.focus = function () {document.activeElement = this;};
Element.prototype.scrollIntoView = () => {};
Element.prototype.getBoundingClientRect = () => ({left: 10, top: 0, width: 800, height: 260});
Element.prototype.getContext = () => new Proxy({}, {get: () => () => ({addColorStop() {}})});
for (const id of ['payload-tooltip', 'route-tooltip']) {
  el(id).classList.remove = () => {};
  el(id.replace('tooltip', 'chart')).parentElement = new Element();
}
sandbox.URLSearchParams = URLSearchParams;
run(shared);
const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)];
assert.equal(scripts.length, 1);
run(scripts[0][1]);
function connect() {
  sockets.at(-1).sendFrame({type:'snapshot', revision:0, broker:{connected:true}, traffic:live});
  assert.equal(el('status-text').textContent, 'MQTT connected');
}
const current = {frames:{multi_ack:3}, ack_remaining:{2:3}, observations:15, unique:10, repeated:5, observers:3, multi_observer:4,
  avg_observations:1.5, multi_percent:40, rx:12, tx:2, unknown:1,
  route_counts:{flood:8, direct:1, other:1}, types:{Request:2, Advert:3, 'Direct message':4, Other:1},
  top_observers:traffic.top_talkers, top_originators:[{node_id:'cd'.repeat(32),name:null,packets:2}], attributed:2};
const snapshot = {enabled:true, retention_seconds:7200, seconds:300, start:1797351000.125,
  end:1797351300.125, complete:true, current, previous:null, traffic};
const full = {...snapshot, start:snapshot.end - 7200, seconds:7200, traffic:live};
async function respond(data, request = requests.at(-1), ok = true) {
  assert.equal(request.options.credentials, 'same-origin');
  assert.equal(request.options.referrerPolicy, 'no-referrer');
  assert.equal(request.options.cache, 'no-store');
  assert.equal(request.options.headers, undefined);
  assert.ok(!request.url.includes('token='));
  request.resolve({ok, json:async () => data});
  await new Promise(setImmediate);
  advance(250);
}
connect();
"""


@pytest.fixture
def check(client, monkeypatch):
  monkeypatch.setenv("CORESCOPE_URL", "https://example.org/")
  monkeypatch.delenv("BEACON_URL", raising=False)
  monkeypatch.setattr(app, "TRAFFIC_HISTORY_SECONDS", 7200)
  monkeypatch.setattr(app, "DASH_API_TOKEN", "private-fixture")
  end = 1797351300.125
  app._record_traffic_event({"ts": end - 500, "dedupe_key": "old", "route": "direct",
                             "payload": "trace", "node_id": "aa" * 32, "name": "Live only"})
  live = app._build_traffic(end)
  monkeypatch.setattr(app, "TRAFFIC_HISTORY_SECONDS", 300)
  app._reset_traffic_state()
  for i in range(10):
    app._record_traffic_event({"ts": end - 299.75 + i * 33.3, "dedupe_key": str(i),
                               "node_id": "ab" * 32, "name": "Short window",
                               "route": "flood" if i < 8 else "direct" if i == 8 else "other",
                               "payload": "advert" if i < 3 else "message" if i < 7 else "other"})
  traffic = app._build_traffic(end)
  traffic["top_talkers"][0]["packets"] = 12
  fixture = json.dumps({"html": client.get("/traffic").text, "shared": client.get("/static/live-ui.js").text,
                        "traffic": traffic, "live": live})

  def execute(body):
    script = PORTS + PAGE + "\n(async () => {\n" + body + "\n})().catch(e => { console.error(e); process.exitCode = 1; });"
    result = subprocess.run(["node", "-e", script], input=fixture, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stdout + result.stderr
  return execute


def test_window_controls_keep_the_stream_live_and_all_painters_in_sync(check):
  check(r"""
assert.deepEqual(requests.map(r => r.url), ['/traffic/window?seconds=0']);
await respond(full);
assert.deepEqual(controls.map(b => +b.dataset.seconds), [0,300,900,3600,21600,43200,86400]);
assert.deepEqual(controls.filter(b => !b.disabled).map(b => +b.dataset.seconds), [0,300,900,3600]);
assert.equal(controls[0].getAttribute('aria-pressed'), 'true');
assert.match(el('window-status').textContent, /live/i);
choose(300);
assert.equal(requests.at(-1).url, '/traffic/window?seconds=300');
await respond(snapshot);
assert.match(el('window-status').textContent, /snapshot/i);
assert.equal(controls[1].getAttribute('aria-pressed'), 'true');
for (let base = 0; base < 20; base++) {
  sockets[0].sendFrame({type:'traffic_update',base,revision:base+1,
    traffic:{...live,unique_packets_total:base+2,route_counts:{direct:base+2}},
    events:[{ts:snapshot.end+base,route:'direct',payload:'advert'}]});
}
advance(5200); emit('resize'); advance(250);
assert.equal(requests.length, 2);
assert.equal(el('packets-total').textContent, '10');
assert.match(el('route-flood-meta').textContent, /^8 packets/);
assert.match(el('payload-advert-meta').textContent, /^3 packets/);
assert.match(el('route-legend').innerHTML, /8 packets/);
assert.match(el('payload-legend').innerHTML, /3 packets/);
assert.match(text(el('talkers-list')), /Short window/);
assert.match(text(el('talkers-list')), /12 observations/);
for (const chart of ['route','payload']) {
  assert.equal(run(`chartState.${chart}.bucketSeconds`), traffic.bucket_seconds);
  assert.equal(run(`chartState.${chart}.points.length`), traffic.history.length);
  assert.match(el(chart+'-window-meta').textContent, /5m window/);
}
assert.equal(run('state.traffic.unique_packets_total'), 21);
assert.equal(run('state.traffic.history.reduce((n, b) => n + b.total, 0)'), 21);
advance(10000);
assert.equal(requests.length, 3);
assert.equal(requests.at(-1).url, '/traffic/window?seconds=300');
const late = requests.at(-1); late.allowLateResponse = true;
choose(0);
assert.equal(late.options.signal.aborted, true);
await respond(full); await respond(snapshot, late);
assert.equal(el('packets-total').textContent, '21');
assert.equal(run('chartState.route.bucketSeconds'), live.bucket_seconds);
assert.equal(sockets.length, 1);
""")

def test_snapshot_compares_unique_classes_and_shows_only_known_originators(check):
  check(r"""
await respond(full);
choose(300);
const hostile = '<img src=x onerror=fail()>';
const previous = {...current, observations:17, unique:8, observers:1,
  types:{Advert:4, [hostile]:4}, route_counts:{flood:2,direct:6,other:0}};
await respond({...snapshot, previous});
assert.match(html, /<details[^>]*id="packet-classes"/);
assert.match(el('comparison-note').textContent, /previous 5m/i);
const compare = text(el('window-comparison'));
assert.match(compare, /Observations\s*15\s*17\s*-2/);
assert.match(compare, /Unique packets\s*10\s*8\s*\+2/);
assert.match(compare, /Active observers\s*3\s*1\s*\+2/);
assert.match(compare, /Flood\s*8\s*2\s*\+6/);
assert.match(text(el('frame-counts')), /Multipart ACK\s*3/);
assert.match(text(el('ack-remaining')), /2 remaining: 3/);
assert.match(text(el('class-counts')), /Request\s*2\s*0\s*\+2/);
assert.ok(text(el('class-counts')).includes(hostile));
assert.match(text(el('class-counts')), /0\s*4\s*-4/);
const efficiency = text(el('efficiency'));
for (const item of ['5 repeated','1.5','4 multi-observer','40%', '12 RX', '2 TX','1 unknown']) {
  assert.ok(efficiency.includes(item), item);
}
assert.match(text(el('originator-coverage')), /2 of 10/);
assert.deepEqual(links(el('originators-list')).map(a=>a.href), ['https://example.org/#/nodes/'+'cd'.repeat(32)]);
assert.deepEqual(links(el('talkers-list')).map(a=>a.href), ['https://example.org/#/nodes/'+'ab'.repeat(32)]);
choose(900);
await respond({...snapshot,seconds:900,complete:false,indexing:true,
  current:{...current,top_originators:[],attributed:0}});
assert.match(el('window-status').textContent, /indexing/i);
assert.match(el('comparison-note').textContent, /unavailable/i);
assert.ok(!text(el('class-counts')).includes(hostile));
assert.equal(links(el('originators-list')).length, 0);
assert.match(text(el('originators-list')), /no known/i);
""")


def test_bins_bursts_keyboard_and_metadata_only_interval_pages(check):
  check(r"""
await respond(full);
choose(300); await respond(snapshot);
const route = el('route-chart'), payload = el('payload-chart');
assert.equal(route.tabIndex, 0);
assert.equal(payload.tabIndex, 0);
click(route, {clientX:54});
const first = requests.at(-1); first.allowLateResponse = true;
assert.equal(first.url, `/traffic/interval?start=${snapshot.start}&end=${traffic.history[0].ts+traffic.bucket_seconds}&limit=50`);
click(payload, {clientX:794});
assert.ok(first.options.signal.aborted);
const url = `/traffic/interval?start=${traffic.history.at(-1).ts}&end=${snapshot.end}&limit=50`;
assert.equal(requests.at(-1).url, url);
const hostile = '<svg onload=fail()>';
const packet = {id:12,ts:1797351300.12,hash:'0011223344556677',node_id:'ab'.repeat(32),name:hostile,
  direction:'rx',type:'Advert',route:'flood',originator:'cd'.repeat(32),raw:'hidden-data'};
const detail = {enabled:true, start:traffic.history.at(-1).ts, end:snapshot.end,
  current, packets:[packet], next_before:11, through:55};
// Only the shared helper decides whether a packet destination exists.
sandbox.DashboardUI.packetLink = (hash, label) => {
  if (!hash) return null;
  const link = new Element('a'); link.href = '/fixture/'+hash; link.textContent = label; return link;
};
await respond(detail);
await respond({...detail,packets:[]}, first);
assert.equal(el('interval-details').hidden, false);
assert.match(text(el('interval-summary')), /15 observations/);
assert.match(text(el('interval-summary')), /10 unique/);
const rows = el('interval-packets');
assert.equal(rows.children.length, 1);
assert.ok(text(rows).includes(hostile));
assert.ok(!text(rows).includes('hidden-data'));
assert.ok(links(rows).some(a => a.href === '/fixture/'+packet.hash));
assert.ok(links(rows).some(a => a.href.endsWith(packet.originator)));
assert.ok(links(rows).some(a => a.href.endsWith(packet.node_id)));
click(el('interval-more'));
assert.equal(requests.at(-1).url, url+'&before=11&through=55');
await respond({...detail,packets:[{...packet,id:10,node_id:null,originator:null,hash:null,name:null}],next_before:null});
assert.equal(rows.children.length, 2);
assert.equal(links(rows.children[1]).length, 0);
assert.equal(el('interval-more').hidden, true);
assert.match(text(el('interval-summary')), /15 observations/);
click(el('interval-close'));
assert.ok(el('interval-details').hidden);
const keydown = key => route.events.get('keydown')({key,preventDefault(){}});
keydown('Home'); keydown('ArrowRight'); keydown('Enter');
const second = traffic.history[1];
assert.equal(requests.at(-1).url, `/traffic/interval?start=${second.ts}&end=${second.ts+second.bucket_seconds}&limit=50`);
await respond({...detail, packets:[],next_before:null});
assert.match(el('interval-status').textContent, /no observations/i);
const burst = el('bursts-list').firstChild;
assert.equal(burst.tagName, 'BUTTON');
click(burst);
const top = traffic.bursts[0];
assert.equal(requests.at(-1).url, `/traffic/interval?start=${top.ts}&end=${Math.min(top.ts+top.bucket_seconds,snapshot.end)}&limit=50`);
const pending = requests.at(-1); pending.allowLateResponse = true;
choose(0);
assert.ok(pending.options.signal.aborted);
await respond(detail, pending);
assert.ok(el('interval-details').hidden);
""")


def test_disabled_retention_and_reconnect_do_not_disrupt_the_live_view(check):
  check(r"""
await respond({enabled:false,retention_seconds:0});
assert.ok(el('window-insights').hidden);
assert.match(el('window-status').textContent, /retention disabled/i);
assert.ok(controls.slice(1).every(button => button.disabled));
assert.equal(el('packets-total').textContent, '1');
assert.match(text(el('talkers-list')), /Live only/);
click(el('route-chart'), {clientX:400});
advance(15000);
assert.equal(requests.length, 1);
sockets[0].emit('close'); advance(1000); connect();
await respond(full);
choose(300); await respond(snapshot);
sockets[1].emit('close'); advance(1000); connect();
assert.equal(requests.at(-1).url, '/traffic/window?seconds=300');
assert.equal(el('packets-total').textContent, '10');
await respond(null, requests.at(-1), false);
assert.match(el('window-status').textContent, /retry/i);
assert.equal(el('packets-total').textContent, '10');
advance(15000);
assert.equal(requests.at(-1).options.referrerPolicy, 'no-referrer');
await respond({enabled:false,retention_seconds:0});
assert.equal(el('packets-total').textContent, '1');
assert.ok(el('window-insights').hidden);
assert.ok(el('originators').hidden);
""")


def test_interval_failure_retry_bound_and_lifecycle(check):
  check(r"""
await respond(full);
choose(21600); assert.equal(requests.length,1);
choose(300);
const ts=snapshot.start;
const bucket={ts,bucket_seconds:7200,total:10};
await respond({...snapshot, end:ts+7200, traffic:{...traffic, history:[bucket],bursts:[bucket]}});
click(el('route-chart'), {clientX:400});
const url=`/traffic/interval?start=${ts}&end=${ts+3600}&limit=50`;
assert.equal(requests.at(-1).url, url);
assert.equal(requests.at(-1).options.referrerPolicy, 'no-referrer');
await respond(null, requests.at(-1), false);
assert.match(el('interval-more').textContent, /retry/i);
click(el('interval-more'));
assert.equal(requests.at(-1).url, url);
await respond({enabled:false});
assert.match(el('interval-status').textContent, /disabled/i);
click(el('payload-chart'), {clientX:400});
const pending = requests.at(-1);
emit('pagehide');
assert.ok(pending.options.signal.aborted);
assert.ok(el('interval-details').hidden);
""")


def test_indexing_can_complete_without_showing_invented_observer_metadata(check):
  check(r"""
await respond({enabled:true,retention_seconds:86400,indexing:true});
assert.match(el('window-status').textContent, /indexing/i);
assert.ok(controls.every(button=>!button.disabled));
choose(300);
const uplink = {node_id:'ab'.repeat(32),name:null,packets:7};
await respond({...snapshot,traffic:{...traffic,top_talkers:[uplink]}});
const observers = text(el('talkers-list'));
assert.match(observers, /7 observations/);
assert.doesNotMatch(observers, /No topic|other|0\.0%/);
""")


def test_interval_breakdown_uses_the_full_summary_and_freezes_newest_bin(check):
  check(r"""
await respond(full);
const observer = {node_id:'ab'.repeat(32),name:'North & West',packets:12};
const totals = {...current,top_observers:[observer]};
run('openInterval({ts:1797351299,bucket_seconds:30},document.getElementById("route-chart"))');
await respond({enabled:true,start:1797351299,end:1797351300.125,packets:[],current:totals,next_before:22});
assert.match(text(el('interval-mix')), /12 RX.*2 TX/);
assert.match(text(el('interval-mix')), /Advert.*3/);
assert.match(text(el('interval-observers')), /North & West.*12/);
assert.equal(links(el('interval-observers'))[0].href,'https://example.org/#/nodes/'+'ab'.repeat(32));
click(el('interval-more'));
assert.match(requests.at(-1).url, /end=1797351300.125&/);
""")
