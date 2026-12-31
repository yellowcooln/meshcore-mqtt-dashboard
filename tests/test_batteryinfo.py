import hashlib
import hmac
import json
import signal
import sqlite3
import subprocess
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from fastapi.testclient import TestClient

import app as dashboard_app


def _build_group_text_raw(secret_hex: str, text: str, sender_timestamp: int) -> str:
  secret = bytes.fromhex(secret_hex)
  channel_hash = hashlib.sha256(secret).digest()[:1]
  secret_mac = secret + (b"\0" * 16)
  plaintext = sender_timestamp.to_bytes(4, "little") + b"\0" + text.encode("utf-8")
  pad_len = (-len(plaintext)) % 16
  plaintext += b"\0" * pad_len

  cipher = Cipher(algorithms.AES(secret), modes.ECB(), backend=default_backend())
  encryptor = cipher.encryptor()
  ciphertext = encryptor.update(plaintext) + encryptor.finalize()
  mac = hmac.new(secret_mac, ciphertext, hashlib.sha256).digest()[:2]

  raw = bytes([0x15, 0x00]) + channel_hash + mac + ciphertext
  return raw.hex().upper()


@pytest.fixture
def battery_db(monkeypatch, tmp_path):
  monkeypatch.setattr(dashboard_app, "packet_db", None)
  monkeypatch.setattr(dashboard_app, "PACKET_DB_PATH", str(tmp_path / "packets.db"))
  monkeypatch.setattr(dashboard_app, "BATTERYINFO_ENABLED", True)
  monkeypatch.setattr(dashboard_app, "BATTERYINFO_CHANNEL_KEY", "12" * 16)
  monkeypatch.setattr(dashboard_app, "last_packet_purge", 0)
  dashboard_app._init_packet_db()
  try:
    yield dashboard_app
  finally:
    dashboard_app._close_packet_db()


@pytest.mark.parametrize("packet_type", ["5", 5])
def test_batteryinfo_backfills_writer_json_after_restart(battery_db, packet_type):
  app = battery_db
  app.BATTERYINFO_ENABLED = False
  raw = _build_group_text_raw(app.BATTERYINFO_CHANNEL_KEY, "North: battery=3.95V 78%", 1710000001)
  topic = "meshcore/BOS/observer/packets"
  node = app.NodeState(node_id="observer", name="Observer")
  packet = {"packet_type": packet_type, "route": "F", "raw": raw.lower()}
  app._save_packet(topic, {"json": packet}, node)
  stored, = app.packet_db.execute("SELECT payload_json FROM packets").fetchone()
  assert json.loads(stored) == packet
  assert app.packet_db.execute("SELECT COUNT(*) FROM batteryinfo_events").fetchone()[0] == 0
  other = _build_group_text_raw(app.BATTERYINFO_CHANNEL_KEY, "South: battery=4.12V 93%", 1710000002)
  with app.packet_db:
    app.packet_db.executemany(
      "INSERT INTO packets (ts, topic, payload_json) VALUES (?, ?, ?)",
      [(time.time(), topic, payload) for payload in (
        '{"packet_type":"5",', 'null', '[]', '{"packet_type":5,"raw":{}}',
        json.dumps({"packet_type": 4, "raw": other}),
        json.dumps({"packet_type": 5, "raw": "not hex"}),
      )],
    )
    app.packet_db.execute(
      "INSERT INTO packets (ts, topic, payload_json) VALUES (?, ?, ?)",
      (time.time(), "observer/status", json.dumps({"packet_type": 5, "raw": other})),
    )
  app._close_packet_db()
  app.BATTERYINFO_ENABLED = True
  app._init_packet_db()
  app._load_batteryinfo_events()
  entries = app._fetch_batteryinfo()["entries"]
  assert [(e["node_id"], e["sender_name"], e["battery_percent"]) for e in entries] == [
    ("observer", "North", 78),
  ]


def test_backfill_repairs_gaps_without_replacing_existing_reports(battery_db):
  app = battery_db
  topic = "meshcore/BOS/observer/packets"
  node = app.NodeState(node_id="observer")
  for index in range(2):
    raw = _build_group_text_raw(app.BATTERYINFO_CHANNEL_KEY, "Hut: battery=3.95V 78%", 1710000000 + index)
    payload = {"json": {"packet_type": 5, "raw": raw}}
    app._save_packet(topic, payload, node)
    if index == 0:
      app._record_batteryinfo_event(topic, payload, node, time.time() - 30)
  original, = app._fetch_batteryinfo()["entries"]
  app._load_batteryinfo_events()
  entries = app._fetch_batteryinfo()["entries"]
  assert [e["sender_timestamp"] for e in entries] == [1710000000, 1710000001]
  assert entries[0] == original


def test_failed_rebuild_preserves_but_never_serves_previous_channel(battery_db, monkeypatch):
  app = battery_db
  topic = "meshcore/BOS/observer/packets"
  node = app.NodeState(node_id="observer")
  raw = _build_group_text_raw(app.BATTERYINFO_CHANNEL_KEY, "Old: battery=3.95V 78%", 1710000001)
  app._record_batteryinfo_event(topic, {"json": {"packet_type": 5, "raw": raw}}, node, time.time())
  previous, = app.packet_db.execute("SELECT * FROM batteryinfo_events").fetchall()
  app.BATTERYINFO_CHANNEL_KEY = "34" * 16
  raw = _build_group_text_raw(app.BATTERYINFO_CHANNEL_KEY, "New: battery=3.95V 78%", 1710000001)
  app._save_packet(topic, {"json": {"packet_type": 5, "raw": raw}}, node)
  with monkeypatch.context() as patch:
    patch.setattr(app, "_decode_group_text_payloads", lambda *_: ({}, "decoder_failed"))
    app._load_batteryinfo_events()
  assert app.packet_db.execute("SELECT * FROM batteryinfo_events").fetchall() == [previous]
  assert app._fetch_batteryinfo()["entries"] == []
  app._load_batteryinfo_events()
  entry, = app._fetch_batteryinfo()["entries"]
  assert entry["sender_name"] == "New"


def test_decoder_accepts_one_shot_and_isolates_worker_requests():
  key = "56" * 16
  text = "Hut: battery=4.10V 92%"
  raw = _build_group_text_raw(key, text, 1710000001)
  command = ["node", dashboard_app.BATTERYINFO_DECODER_PATH]
  request = json.dumps({"channelKey": key, "rawHexes": [raw.lower(), "xyz", None, {}]})
  result = subprocess.run(command, text=True, input=request, capture_output=True, timeout=5, check=True)
  decoded = json.loads(result.stdout)
  assert decoded["results"][raw]["text"] == text
  invalid = '{"channelKey":"' + key + '",'
  lines = [request, invalid, request.replace(key, "78" * 16), request]
  result = subprocess.run(
    command + ["--worker"], text=True, input="\n".join(lines) + "\n", capture_output=True, timeout=5,
  )
  assert key not in result.stderr and key not in result.stdout
  assert result.returncode == 0
  first, malformed, wrong_channel, last = map(json.loads, result.stdout.splitlines())
  assert first == last == decoded
  assert malformed.get("error")
  assert wrong_channel == {"results": {}}


def test_direct_live_updates_only_after_new_commit(battery_db, monkeypatch):
  app = battery_db
  topic = "meshcore/BOS/observer/packets"
  node = app.NodeState(node_id="observer")
  raw = _build_group_text_raw(app.BATTERYINFO_CHANNEL_KEY, "Hut: battery=3.95V 78%", 1710000001)
  other = _build_group_text_raw(app.BATTERYINFO_CHANNEL_KEY, "Hut: hello", 1710000002)
  notices = []

  def notify(message):
    assert not app.packet_db_lock.locked()
    reader = sqlite3.connect(app.PACKET_DB_PATH)
    try:
      count, = reader.execute("SELECT COUNT(*) FROM batteryinfo_events").fetchone()
      notices.append((message, count))
    finally:
      reader.close()

  monkeypatch.setattr(app, "_queue_broadcast", notify)
  for packet_type, value in ((5, other), (2, raw), (5, raw), ("5", raw.lower())):
    app._record_batteryinfo_event(topic, {"json": {"packet_type": packet_type, "raw": value}}, node, time.time())
  assert notices == [({"type": "battery_update"}, 1)]


@pytest.fixture
def decoder_children(monkeypatch):
  children = []
  popen = subprocess.Popen

  def track(*args, **kwargs):
    child = popen(*args, **kwargs)
    children.append(child)
    return child

  monkeypatch.setattr(subprocess, "Popen", track)
  return children


def test_decoder_reused_across_backfill_and_mqtt_then_drained(battery_db, decoder_children, monkeypatch):
  app = battery_db
  for name, value in {
    "nodes": {}, "name_cache": {}, "delivery": dashboard_app.Delivery(), "message_times": deque(),
    "message_total": 0, "last_message_at": 0, "traffic_events": deque(), "traffic_identity_seen": {},
    "traffic_identity_queue": deque(), "traffic_packets_total": 0, "last_traffic_packet_at": 0,
  }.items():
    monkeypatch.setattr(app, name, value)
  topic = "meshcore/BOS/observer/packets"
  packets = [{
    "packet_type": 5, "name": f"Observer {i}",
    "raw": _build_group_text_raw(app.BATTERYINFO_CHANNEL_KEY, "Hut: battery=3.95V 78%", 1710000000 + i),
  } for i in range(3)]
  app._save_packet(topic, {"json": packets[0]}, app.NodeState(node_id="observer"))
  notices = []
  monkeypatch.setattr(app, "_queue_broadcast", notices.append)
  caller = threading.current_thread()
  decoding_threads = []
  decode = app._decode_group_text_payloads

  def observe(*args):
    decoding_threads.append(threading.current_thread())
    return decode(*args)

  app._start_decoder()
  try:
    app._load_batteryinfo_events()
    assert app._fetch_batteryinfo()["stats"]["reports"] == 1
    assert not notices
    monkeypatch.setattr(app, "_decode_group_text_payloads", observe)
    for packet in (packets[1], packets[1], packets[2]):
      app.mqtt_on_message(None, None, SimpleNamespace(
        topic=topic, payload=json.dumps(packet).encode(), retain=False,
      ))
    assert app._decoder_health()["healthy"] is True
  finally:
    app._stop_decoder()
  assert decoding_threads and all(t is not caller and not t.is_alive() for t in decoding_threads)
  assert len(decoder_children) == 1
  child, = decoder_children
  assert child.returncode is not None and child.stdin.closed and child.stdout.closed
  assert app.BATTERYINFO_CHANNEL_KEY not in repr(child.args)
  entries = app._fetch_batteryinfo()["entries"]
  assert [e["sender_timestamp"] for e in entries] == [1710000000, 1710000001, 1710000002]
  assert [e["packet_name"] for e in entries[1:]] == ["Observer 1", "Observer 2"]
  assert notices and all(message == {"type": "battery_update"} for message in notices)


@pytest.mark.parametrize("failure", ["exit", "stall"])
def test_worker_retries_interrupted_batch_and_reaps_children(battery_db, decoder_children, monkeypatch, failure):
  app = battery_db
  app._start_decoder()
  try:
    child, = decoder_children
    if failure == "exit":
      child.kill()
      child.wait(timeout=2)
      assert app._decoder_health()["healthy"] is False
    else:
      child.send_signal(signal.SIGSTOP)
    monkeypatch.setattr(app, "_DECODER_TIMEOUT", 1.0)
    raw = _build_group_text_raw(app.BATTERYINFO_CHANNEL_KEY, "Hill: battery=4.10V 92%", 1710000001)
    app._record_batteryinfo_event(
      "observer/packets", {"json": {"packet_type": 5, "raw": raw}}, app.NodeState(node_id="observer"), time.time(),
    )
  finally:
    app._stop_decoder()
  assert app._fetch_batteryinfo()["stats"]["reports"] == 1
  assert len(decoder_children) == 2
  assert all(c.returncode is not None and c.stdin.closed and c.stdout.closed for c in decoder_children)


def test_bad_worker_response_is_not_a_success_or_a_secret_leak(battery_db, monkeypatch, tmp_path, capfd):
  app = battery_db
  key = app.BATTERYINFO_CHANNEL_KEY
  raw = _build_group_text_raw(key, "Hill: battery=4.10V 92%", 1710000001)
  script = tmp_path / "bad.cjs"
  script.write_text("""
    const rl = require('node:readline').createInterface({input: process.stdin});
    rl.on('line', line => {
      console.error(line);
      const {rawHexes} = JSON.parse(line);
      console.log(JSON.stringify({results: rawHexes.length ? {[rawHexes[0]]: {text: []}} : {}}));
    });
  """)
  real_path = app.BATTERYINFO_DECODER_PATH
  monkeypatch.setattr(app, "BATTERYINFO_DECODER_PATH", str(script))
  app._start_decoder()
  try:
    results, error = app._decode_group_text_payloads([raw], key)
    assert error and not results
    status = app._decoder_health()
    assert status["healthy"] is False
    monkeypatch.setattr(app, "BATTERYINFO_DECODER_PATH", real_path)
    results, error = app._decode_group_text_payloads([raw], key)
    assert not error and results[raw]["text"] == "Hill: battery=4.10V 92%"
    assert app._decoder_health()["healthy"] is True
  finally:
    app._stop_decoder()
  logs = repr(capfd.readouterr()) + repr(status)
  assert key not in logs and raw not in logs


def test_backpressure_and_drain_do_not_drop_reports(battery_db, monkeypatch):
  app = battery_db
  monkeypatch.setattr(app, "_DECODER_QUEUE_SIZE", 1)
  entered = threading.Event()
  release = threading.Event()
  original = app._process_batteryinfo_batch

  def blocked(*args):
    entered.set()
    assert release.wait(5)
    original(*args)

  def submit(index):
    raw = _build_group_text_raw(app.BATTERYINFO_CHANNEL_KEY, "Hill: battery=4.10V 92%", 1710000000 + index)
    app._record_batteryinfo_event(
      "observer/packets", {"json": {"packet_type": 5, "raw": raw}}, app.NodeState(node_id="observer"), time.time(),
    )

  monkeypatch.setattr(app, "_process_batteryinfo_batch", blocked)
  app._start_decoder()
  try:
    with ThreadPoolExecutor(max_workers=1) as producer:
      try:
        producer.submit(submit, 0).result(timeout=2)
        assert entered.wait(2)
        producer.submit(submit, 1).result(timeout=2)
        last = producer.submit(submit, 2)
        with pytest.raises(TimeoutError):
          last.result(timeout=0.1)
        assert app._decoder_health()["pending"] == 1
      finally:
        release.set()
      last.result(timeout=2)
  finally:
    app._stop_decoder()
  assert [e["sender_timestamp"] for e in app._fetch_batteryinfo()["entries"]] == [1710000000, 1710000001, 1710000002]


def test_disabled_or_invalid_configuration_never_starts_node(battery_db, decoder_children):
  app = battery_db
  for enabled, key in ((False, "12" * 16), (True, ""), (True, "zz" * 16), (True, "12  " + "34" * 14)):
    app.BATTERYINFO_ENABLED = enabled
    app.BATTERYINFO_CHANNEL_KEY = key
    app._start_decoder()
    try:
      if not enabled:
        assert app._decoder_health()["healthy"] is True
    finally:
      app._stop_decoder()
  assert not decoder_children


def test_malformed_group_text_is_rejected_before_node(battery_db, decoder_children):
  app = battery_db
  invalid = ["ZZ", None, "15000", ["150000"], {"key": "150000"}, "AB" * 65536]
  for value in invalid:
    app._record_batteryinfo_event(
      "observer/packets", {"json": {"packet_type": 5, "raw": value}}, app.NodeState(node_id="observer"), time.time(),
    )
  for value in (None, 5, '{"packet_type":5,"raw":"150000"}', []):
    app._record_batteryinfo_event("observer/packets", {"json": value}, app.NodeState(node_id="observer"), time.time())
  assert not decoder_children
  assert app._decode_group_text_payloads(invalid, app.BATTERYINFO_CHANNEL_KEY) == ({}, "")
  assert not decoder_children
  assert app._parse_batteryinfo_message("battery=" + "9" * 400 + "V 92%") is None


def test_failed_thread_start_does_not_orphan_node(battery_db, decoder_children, monkeypatch):
  app = battery_db

  def fail_start(thread):
    raise RuntimeError("cannot launch")

  monkeypatch.setattr(threading.Thread, "start", fail_start)
  try:
    with pytest.raises(RuntimeError, match="cannot launch"):
      app._start_decoder()
    assert all(child.returncode is not None for child in decoder_children)
  finally:
    for child in decoder_children:
      if child.poll() is None:
        child.kill()
        child.wait(timeout=2)
        child.stdin.close()
        child.stdout.close()


def test_streamed_backfill_handles_large_frames_and_dedupes_across_batches(battery_db, decoder_children):
  app = battery_db
  topic = "meshcore/BOS/observer/packets"
  now = time.time() - 2
  packets = []
  for i in range(520):
    raw = _build_group_text_raw(app.BATTERYINFO_CHANNEL_KEY, "Hill: battery=4.10V 92%", 1710000000 + i)
    packets.append((now, topic, json.dumps({"packet_type": "5", "raw": raw})))
  with app.packet_db:
    app.packet_db.executemany(
      "INSERT INTO packets (ts, topic, payload_json) VALUES (?, ?, ?)", packets + packets[:5],
    )
  app._start_decoder()
  try:
    app._load_batteryinfo_events()
    assert app._decoder_health()["healthy"] is True
  finally:
    app._stop_decoder()
  assert len(decoder_children) == 1
  assert app._fetch_batteryinfo()["stats"]["reports"] == len(packets)


def test_batteryinfo_data_decodes_and_dedupes_channel_reports(monkeypatch, tmp_path):
  monkeypatch.setattr(dashboard_app, "start_mqtt", lambda: None)
  monkeypatch.setattr(dashboard_app, "stop_mqtt", lambda: None)
  monkeypatch.setattr(dashboard_app, "_load_role_overrides", lambda: {})
  db_path = tmp_path / "batteryinfo.db"
  original_path = dashboard_app.PACKET_DB_PATH
  original_db = dashboard_app.packet_db
  original_enabled = dashboard_app.BATTERYINFO_ENABLED
  original_key = dashboard_app.BATTERYINFO_CHANNEL_KEY

  secret_hex = "1cbfc5bff8423774fbf3f5c8db09c60d"
  raw_one = _build_group_text_raw(
    secret_hex,
    "ProMicro Repeater: battery=5.45v 100% temp=19.5c hum=na% press=nahPa alt=nam",
    1710000001,
  )
  raw_two = _build_group_text_raw(
    secret_hex,
    "GRF - POTTER HILL: battery=3.97V 80%",
    1710000301,
  )
  packet_one = (
    '{"packet_type":"5","route":"F","hash":"hash-1","raw":"%s"}'
    % raw_one
  )
  packet_two = (
    '{"packet_type":"5","route":"F","hash":"hash-2","raw":"%s"}'
    % raw_two
  )
  base_ts = time.time() - 60

  try:
    dashboard_app.packet_db = None
    dashboard_app.PACKET_DB_PATH = str(db_path)
    dashboard_app.BATTERYINFO_ENABLED = True
    dashboard_app.BATTERYINFO_CHANNEL_KEY = secret_hex
    dashboard_app._init_packet_db()

    with dashboard_app.packet_db_lock:
      dashboard_app.packet_db.executemany(
        """
        INSERT INTO packets (ts, topic, node_id, name, role, payload_text, payload_json)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        [
          (base_ts, "meshcore/BOS/node-a/packets", "node-a", "Observer A", None, packet_one, packet_one),
          (base_ts + 1, "meshcore/BOS/node-b/packets", "node-b", "Observer B", None, packet_one, packet_one),
          (base_ts + 60, "meshcore/BOS/node-c/packets", "node-c", "Observer C", None, packet_two, packet_two),
        ],
      )
      dashboard_app.packet_db.commit()

    dashboard_app._close_packet_db()
    with TestClient(dashboard_app.app) as client:
      html = client.get("/batteryinfo")
      assert html.status_code == 200
      response = client.get("/batteryinfo/data")
      assert response.status_code == 200
      with dashboard_app.packet_db_lock:
        persisted = dashboard_app.packet_db.execute(
          "SELECT COUNT(*) FROM batteryinfo_events"
        ).fetchone()[0]

    payload = response.json()
    assert payload["enabled"] is True
    assert payload["stats"]["reports"] == 2
    assert payload["stats"]["nodes"] == 2
    assert persisted == 2
    assert payload["entries"][0]["sender_name"] == "ProMicro Repeater"
    assert payload["entries"][0]["battery_v"] == 5.45
    assert payload["entries"][0]["battery_percent"] == 100
    assert payload["entries"][0]["temp_c"] == 19.5
    assert payload["entries"][0]["humidity_percent"] is None
    assert payload["entries"][1]["sender_name"] == "GRF - POTTER HILL"
    assert payload["entries"][1]["battery_percent"] == 80
    assert payload["nodes"][0]["sender_name"] == "GRF - POTTER HILL"
  finally:
    dashboard_app._close_packet_db()
    dashboard_app.packet_db = original_db
    dashboard_app.PACKET_DB_PATH = original_path
    dashboard_app.BATTERYINFO_ENABLED = original_enabled
    dashboard_app.BATTERYINFO_CHANNEL_KEY = original_key


def test_batteryinfo_data_is_disabled_without_channel_key(monkeypatch, tmp_path):
  db_path = tmp_path / "batteryinfo-disabled.db"
  original_path = dashboard_app.PACKET_DB_PATH
  original_db = dashboard_app.packet_db
  original_enabled = dashboard_app.BATTERYINFO_ENABLED
  original_key = dashboard_app.BATTERYINFO_CHANNEL_KEY

  try:
    dashboard_app.packet_db = None
    dashboard_app.PACKET_DB_PATH = str(db_path)
    dashboard_app.BATTERYINFO_ENABLED = True
    dashboard_app.BATTERYINFO_CHANNEL_KEY = ""
    dashboard_app._init_packet_db()

    payload = dashboard_app._fetch_batteryinfo(now=500.0)
    assert payload["enabled"] is False
    assert payload["reason"] == "missing_channel_key"
  finally:
    dashboard_app._close_packet_db()
    dashboard_app.packet_db = original_db
    dashboard_app.PACKET_DB_PATH = original_path
    dashboard_app.BATTERYINFO_ENABLED = original_enabled
    dashboard_app.BATTERYINFO_CHANNEL_KEY = original_key


def test_batteryinfo_routes_404_when_disabled(client):
  html = client.get("/batteryinfo")
  assert html.status_code == 404
  data = client.get("/batteryinfo/data")
  assert data.status_code == 404
  index = client.get("/")
  assert 'href="/batteryinfo"' not in index.text
  traffic = client.get("/traffic")
  assert 'href="/batteryinfo"' not in traffic.text


def test_mqtt_message_does_not_enter_battery_path_when_disabled(monkeypatch):
  dashboard_app.BATTERYINFO_ENABLED = False
  monkeypatch.setattr(dashboard_app, "delivery", dashboard_app.Delivery())
  monkeypatch.setattr(dashboard_app, "_decode_payload", lambda payload: {"json": {"packet_type": "5"}})
  monkeypatch.setattr(dashboard_app, "_is_sys_topic", lambda topic: False)
  monkeypatch.setattr(dashboard_app, "_should_ignore_retained_message", lambda topic, msg: False)
  monkeypatch.setattr(dashboard_app, "_extract_packet_event", lambda topic, payload_info: None)
  monkeypatch.setattr(
    dashboard_app,
    "_update_node",
    lambda topic, payload_info: dashboard_app.NodeState(node_id="node-a", last_seen=time.time()),
  )
  monkeypatch.setattr(dashboard_app, "_record_message", lambda: None)
  monkeypatch.setattr(dashboard_app, "_save_packet", lambda topic, payload_info, node: None)
  monkeypatch.setattr(dashboard_app, "_record_traffic_event", lambda packet_event: None)
  monkeypatch.setattr(
    dashboard_app,
    "_build_stats",
    lambda now: pytest.fail("stats should not be built when no websocket clients are connected"),
  )
  monkeypatch.setattr(
    dashboard_app,
    "_build_traffic",
    lambda now, include_history=True: pytest.fail("traffic summary should not be built when no websocket clients are connected"),
  )
  monkeypatch.setattr(
    dashboard_app,
    "_queue_broadcast",
    lambda message: pytest.fail("broadcasts should not be queued when no websocket clients are connected"),
  )
  monkeypatch.setattr(
    dashboard_app,
    "_record_batteryinfo_event",
    lambda *args, **kwargs: pytest.fail("battery decoder path should not run when disabled"),
  )

  msg = SimpleNamespace(topic="meshcore/BOS/node-a/packets", payload=b"{}", retain=False)
  dashboard_app.mqtt_on_message(None, None, msg)


def test_invalid_name_does_not_roll_back_valid_battery_reports(battery_db):
  app = battery_db
  raw = [_build_group_text_raw(app.BATTERYINFO_CHANNEL_KEY, "Hill: battery=4.1V 95%", 1710000000+i)
         for i in range(2)]
  rows = [(time.time(), "sensor/packets", "node", name, value)
          for name, value in zip(["bad\ud800", "ok"], raw)]
  app._process_batteryinfo_batch(rows, app.BATTERYINFO_CHANNEL_KEY)
  assert app._fetch_batteryinfo()["stats"]["reports"] == 2


def test_decoder_retries_batch_after_transient_database_error(battery_db, monkeypatch):
  app = battery_db
  save = app._persist_batteryinfo_entries
  calls = []
  def fail_once(*args, **kwargs):
    calls.append(True)
    if len(calls) == 1:
      raise sqlite3.OperationalError("transient")
    return save(*args, **kwargs)
  monkeypatch.setattr(app, "_persist_batteryinfo_entries", fail_once)
  raw = _build_group_text_raw(app.BATTERYINFO_CHANNEL_KEY, "Hill: battery=4.1V 95%", 1710000000)
  app._start_decoder()
  try:
    app._record_batteryinfo_event("node/packets", {"json": {"packet_type": 5, "raw": raw}},
                                  app.NodeState(node_id="node"), time.time())
  finally:
    app._stop_decoder()
  assert len(calls) == 2
  assert app._fetch_batteryinfo()["stats"]["reports"] == 1


def test_decoder_transport_paths_and_wrong_envelopes():
  key = "56" * 16
  raw = _build_group_text_raw(key, "Hut: battery=4.10V 92%", 1710000001)
  body = raw[4:]
  good = [raw, "140102030400" + body, "170102030460" + "AA" * 64 + body,
          "1681AABBCC" + body]
  bad = ["1596" + "AA" * 66 + body, "15C0" + body, "1900" + body,
         "5500" + body, "14010203", raw[:-2], raw + "00", "15FF", "15F"]
  result = subprocess.run(["node", dashboard_app.BATTERYINFO_DECODER_PATH], text=True,
                          input=json.dumps({"channelKey": key, "rawHexes": bad + good}),
                          capture_output=True, timeout=5, check=True)
  decoded = json.loads(result.stdout)["results"]
  assert set(decoded) == set(good)
  assert all(decoded[packet] == decoded[raw] for packet in good)
