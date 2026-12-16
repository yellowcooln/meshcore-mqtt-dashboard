const assert = require('node:assert/strict');

module.exports = async ({ fixture, sockets, timers, emit, run, advance, visibility, requests, element }) => {
  const settle = () => new Promise(resolve => setImmediate(resolve));
  const {page} = fixture;
  if (page === 'traffic') run('globalThis.chartPaints = 0; renderCharts = () => chartPaints++');
  const first = sockets[0];
  const snapshot = {type: 'snapshot', revision: 0, broker: {connected: true}, ...fixture.snapshot};
  const status = () => element('status-text').textContent;
  assert.equal(sockets.length, 1);
  assert.equal(first.url, `wss://fixture.invalid:8443/ws?page=${page}&stream=2`);
  first.sendFrame(snapshot);
  assert.equal(status(), 'MQTT connected');
  first.sendFrame({type: 'broker_status', base: 0, revision: 1, broker: {connected: false}});
  advance(250);
  assert.equal(status(), 'MQTT disconnected');
  first.emit('close');
  advance(250);
  assert.match(status(), /stream offline/i);
  advance(750);
  assert.equal(sockets.length, 2);
  assert.equal(sockets[1].url, first.url);
  sockets[1].sendFrame(snapshot);
  assert.equal(status(), 'MQTT connected');
  first.emit('error');
  first.sendFrame({type: 'broker_status', base: 1, revision: 2, broker: {connected: false}});
  advance(2000);
  assert.equal(status(), 'MQTT connected');
  assert.equal(sockets[1].closed, false);
  assert.equal(sockets.length, 2);

  if (page === 'dashboard') {
    let ws = sockets[1];
    const node = {node_id: 'a', name: 'Alpha', last_seen: 1710000301.125};
    ws.sendFrame({type: 'node_update', node, base: 0, revision: 1});
    ws.sendFrame({type: 'heartbeat', base: 1, revision: 2});
    ws.sendFrame({type: 'stats_update', base: 2, revision: 3, stats: {messages_total: 7}});
    ws.sendFrame({type: 'sys_update', base: 3, revision: 4, topic: '$SYS/load', value: 9});
    advance(250);
    assert.equal(run('state.stats.messages_total'), 7);
    assert.equal(run('state.sysTopics["$SYS/load"].value'), 9);
    const row = element('node-table').firstChild;
    assert.equal(row.children[1].textContent, 'Alpha');
    assert.equal(run('selectedNodeId'), null, 'a live update must not choose a node');
    row.events.get('click')();
    assert.equal(run('selectedNodeId'), 'a');
    ws.sendFrame({type: 'node_remove', node_id: 'a', base: 5, revision: 6});
    assert.ok(ws.closed, 'gap must reconnect before applying the frame');
    assert.ok(run('state.nodes.has("a")'));
    advance(1000);
    ws = sockets.at(-1);
    ws.sendFrame({...snapshot, nodes: [node]});
    assert.equal(element('node-table').firstChild, row);
    assert.equal(run('selectedNodeId'), 'a');
    assert.equal(run('state.sysTopics["$SYS/load"]'), undefined);
    ws.sendFrame({type: 'node_remove', node_id: 'a', base: 0, revision: 1});
    assert.equal(run('selectedNodeId'), null);
    assert.equal(run('state.nodes.size'), 0);
    ws.sendFrame({type: 'heartbeat', base: 0, revision: 1});
    assert.ok(ws.closed, 'duplicate revision must resync');
    advance(1000);
    for (const invalid of [
      {type: 'heartbeat', base: 0, revision: 2},
      {type: 'heartbeat', base: 0, revision: '1'},
      {type: 'node_update', node: {}, base: 0, revision: 1},
      {type: 'stats_update', stats: null, base: 0, revision: 1},
      {type: 'broker_status', broker: {}, base: 0, revision: 1},
      {type: 'broker_status', broker: {connected: true, transport: {}}, base: 0, revision: 1},
      {type: 'broker_status', broker: {connected: true, external_url: 2}, base: 0, revision: 1},
      {type: 'unrecognized', base: 0, revision: 1},
      snapshot, null, '{'
    ]) {
      ws = sockets.at(-1);
      ws.sendFrame(snapshot);
      assert.ok(!ws.closed);
      assert.equal(run('selectedNodeId'), null);
      ws.emit('message', {data: typeof invalid === 'string' ? invalid : JSON.stringify(invalid)});
      assert.ok(ws.closed, `invalid frame: ${JSON.stringify(invalid)}`);
      assert.equal(run('state.nodes.size'), 0);
      advance(1000);
    }
    for (const [i, invalid] of [
      {type: 'heartbeat', base: 0, revision: 1},
      {...snapshot, revision: 1},
      {...snapshot, nodes: null},
      {...snapshot, nodes: [node, {node_id: null}]},
      {...snapshot, sys_topics: []},
      {...snapshot, broker: null}
    ].entries()) {
      ws = sockets.at(-1);
      ws.emit('open');
      ws.sendFrame(invalid);
      assert.ok(ws.closed, 'first frame must be a valid snapshot');
      assert.equal(run('state.nodes.size'), 0);
      advance(Math.min(2000 * (2 ** i), 30000) - 1);
      assert.equal(ws, sockets.at(-1), 'opening without a snapshot must not reset backoff');
      advance(1);
      assert.notEqual(ws, sockets.at(-1));
    }
    ws = sockets.at(-1);
    ws.sendFrame({...snapshot, nodes: [node]});
    assert.equal(run('selectedNodeId'), null, 'a new snapshot must not choose a node');
    element('node-table').firstChild.events.get('keydown')({key:'Enter',preventDefault(){}});
    assert.equal(run('selectedNodeId'), 'a');
    ws.emit('error');
    ws.emit('close');
    advance(1000);
    sockets.at(-1).sendFrame(snapshot);
    assert.equal(run('selectedNodeId'), null, 'snapshot clears a vanished selection');
    assert.equal(element('node-table').firstChild, null);
  }

  if (page === 'traffic') {
    const ws = sockets.at(-1);
    const event = {ts: 1710000301.125, route: 'direct', payload: 'message'};
    const update = {type: 'traffic_update', base: 0, revision: 1, events: [event, event],
      traffic: {...snapshot.traffic, history: undefined, unique_packets_total: 2}};
    const paints = run('chartPaints');
    visibility(true);
    ws.sendFrame(update);
    advance(3000);
    assert.equal(run('state.traffic.history.at(-1).total'), 2);
    assert.equal(run('chartPaints'), paints);
    visibility(false);
    advance(250);
    assert.equal(run('chartPaints'), paints + 1);
    ws.sendFrame({...update, base: 1, revision: 2, events: [event, {ts: null}]});
    assert.equal(run('state.traffic.history.at(-1).total'), 2, 'reject the complete bad batch');
    assert.ok(ws.closed);
    advance(1000);
    sockets.at(-1).sendFrame(snapshot);
    assert.equal(run('state.traffic.history.at(-1).total'), 0, 'fresh snapshot replaces history');
  }

  if (page === 'neighbors') {
    const ws = sockets.at(-1);
    const topology = () => JSON.parse(run('JSON.stringify(state.topology)'));
    const table = element('neighbor-table');
    table.firstChild.events.get('click')();
    assert.equal(run('state.selected.type'), 'link');
    ws.sendFrame({type: 'neighbors_delta', base: 0, revision: 1, upsert: fixture.upsert, removed: []});
    assert.equal(run('state.selected'), null, 'replaced observer lost the selected link');
    for (const field of ['observers', 'links', 'stats', 'devices']) {
      assert.deepEqual(topology()[field], fixture.expected[field], field);
    }
    advance(250);
    assert.equal(table.children.length, 2);
    const removed = [fixture.upsert[1].observer_id];
    ws.sendFrame({type: 'neighbors_delta', base: 1, revision: 2, upsert: [], removed});
    advance(250);
    assert.equal(topology().devices.length, 1, 'keep zero-link observers but prune orphans');
    assert.equal(topology().stats.links, 0);
    assert.equal(element('topology-graph').children.length, 1);
    ws.sendFrame({type: 'neighbors_delta', base: 2, revision: 3, upsert: [{neighbors: []}], removed});
    assert.ok(ws.closed);
    assert.equal(topology().devices.length, 1);
    advance(1000);
    sockets.at(-1).sendFrame(snapshot);
    assert.deepEqual(topology(), snapshot.neighbors);
  }

  if (page === 'battery') {
    const ws = sockets.at(-1);
    const entry = {sender_name: '<A>', ts: 1710000301.125, text: '<hello>', battery_v: 3.94, battery_percent: 80};
    const good = {enabled: true, entries: [entry], nodes: [entry], stats: {reports: 1, nodes: 1,
      latest_report_at: entry.ts, latest_battery_v: entry.battery_v, latest_battery_percent: entry.battery_percent}};
    async function finish(request, data, ok = true) {
      request.resolve({ok, json: async () => data});
      await settle();
      advance(250);
    }
    assert.equal(requests.length, 1, 'snapshot refreshes are single-flight');
    await finish(requests[0], good);
    assert.equal(element('reports-count').textContent, '1');
    assert.equal(requests.length, 2, 'reconnection catches up without needing a new report');
    await finish(requests[1], good);
    const before = element('recent-table').innerHTML;
    assert.match(before, /&lt;hello&gt;/);
    const chart = element('chart-battery-v').innerHTML;
    assert.match(chart, /<circle/);
    for (let i = 0; i < 100; i++) ws.sendFrame({type: 'battery_update', base: i, revision: i + 1});
    assert.equal(requests.length, 3);
    await finish(requests[2], fixture.disabled, false);
    assert.equal(element('recent-table').innerHTML, before);
    assert.equal(element('chart-battery-v').innerHTML, chart);
    assert.equal(element('reports-count').textContent, '1');
    assert.match(element('channel-text').textContent, /refresh failed/i);
    assert.equal(requests.length, 4, 'all outstanding notices coalesce into one trailing fetch');
    const next = {...good, entries: [entry, {...entry, text: 'updated'}], stats: {...good.stats, reports: 2}};
    await finish(requests[3], next);
    assert.equal(element('reports-count').textContent, '2');
    assert.match(element('recent-table').innerHTML, /updated/);
    assert.equal(element('channel-text').textContent, 'Channel Ready');
    assert.equal(requests.length, 4);
    ws.sendFrame({type: 'battery_update', base: 100, revision: 101});
    await finish(requests[4], {...good, entries: [null]});
    assert.equal(element('reports-count').textContent, '2', 'malformed data cannot replace good content');
    ws.sendFrame({type: 'battery_update', base: 101, revision: 102});
    const old = requests[5];
    old.allowLateResponse = true;
    emit('pagehide', {persisted: true});
    assert.ok(old.options.signal.aborted);
    assert.equal(timers.size, 0);
    emit('pageshow', {persisted: true});
    sockets.at(-1).sendFrame(snapshot);
    await finish(requests[6], fixture.disabled);
    assert.equal(element('channel-text').textContent, 'Channel Disabled');
    await finish(old, next);
    assert.equal(element('channel-text').textContent, 'Channel Disabled', 'old fetch cannot overwrite restored page');
  } else {
    assert.equal(requests.length, 0, 'stream recovery must not require a protected HTTP API');
  }

  const synced = sockets.at(-1);
  for (let i = 0; i < 5; i++) {
    advance(10000);
    synced.sendFrame({type: 'heartbeat', base: i, revision: i + 1});
  }
  assert.ok(!synced.closed, 'a quiet broker with healthy heartbeats is still live');
  advance(35000);
  await settle();
  if (page === 'battery') {
    assert.equal(requests.length, 8, 'occasional fallback without notices');
    assert.ok(requests.at(-1).options.signal.aborted, 'finite timeout for stalled HTTP refresh');
  }
  assert.ok(synced.closed, 'silence must trigger a resync');
  assert.match(status(), /stream offline/i);
  advance(1000);
  const waiting = sockets.at(-1);
  assert.notEqual(waiting, synced);
  advance(35000);
  assert.ok(waiting.closed, 'handshake / first snapshot timeout');
  const count = sockets.length;
  emit('pagehide', {persisted: true});
  assert.equal(timers.size, 0, 'pagehide clears retries and intervals');
  advance(60000);
  assert.equal(sockets.length, count);
  emit('pageshow', {persisted: true});
  emit('pageshow', {persisted: true});
  assert.equal(sockets.length, count + 1);
  const restored = sockets.at(-1);
  restored.sendFrame(snapshot);
  assert.equal(status(), 'MQTT connected');
  restored.sendFrame({type: 'broker_status', base: 0, revision: 1, broker: {connected: false}});
  emit('pagehide');
  assert.ok(restored.closed);
  restored.emit('close');
  await settle();
  assert.equal(timers.size, 0, 'no pending paint, watchdog or network work survives pagehide');
  for (const {url, options} of requests) {
    assert.equal(url, '/batteryinfo/data');
    assert.equal(options.cache, 'no-store');
    assert.equal(options.headers, undefined);
    assert.equal(options.referrerPolicy, 'no-referrer', 'do not send a query token via Referer');
  }
};
