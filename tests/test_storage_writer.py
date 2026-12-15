import json
import sqlite3
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from types import SimpleNamespace

import pytest

import app
import packet_writer


@pytest.fixture
def database(monkeypatch, tmp_path):
  monkeypatch.setattr(app, "PACKET_DB_PATH", str(tmp_path / "packets.db"))
  monkeypatch.setattr(app, "packet_db", None)
  monkeypatch.setattr(app, "PACKET_RETENTION_SECONDS", 7200)
  monkeypatch.setattr(app, "BATTERYINFO_RETENTION_SECONDS", 172800)
  monkeypatch.setattr(app, "last_packet_purge", 0.0)
  app._init_packet_db()
  try:
    yield app.packet_db
  finally:
    app._stop_writer()
    app._close_packet_db()


def seed_battery(now, expired=1):
  ages = [(3, "retained"), (48, "boundary")] + [(49, f"expired{i}") for i in range(expired)]
  app._persist_batteryinfo_entries([
    dict(ts=now - hours * 3600, dedupe_key=key, sender_timestamp=1,
         sender_name="Sensor", topic="test/packets", text="report",
         message_body="report", battery_v=4.1, battery_percent=95)
    for hours, key in ages
  ], "test")


@pytest.mark.parametrize("owner", ["packet", "traffic"])
def test_synchronous_retention_uses_each_tables_window(database, monkeypatch, owner):
  now = 200000.0
  monkeypatch.setattr(app.time, "time", lambda: now)
  seed_battery(now)
  with database:
    database.execute("INSERT INTO packets(ts, topic) VALUES (?, 'old')", (now - 7201,))
    database.execute("""INSERT INTO traffic_events(ts, dedupe_key, route_class, payload_class)
      VALUES (?, 'old', 'flood', 'trace')""", (now - 7201,))
  if owner == "packet":
    app._save_packet("current/status", {}, app.NodeState("test"))
  else:
    app._persist_traffic_event({"ts": now, "dedupe_key": "current"})
  assert database.execute("SELECT dedupe_key FROM batteryinfo_events ORDER BY id").fetchall() == [
    ("retained",), ("boundary",),
  ]
  assert database.execute("SELECT topic FROM packets").fetchall() == (
    [("current/status",)] if owner == "packet" else []
  )
  assert database.execute("SELECT dedupe_key FROM traffic_events").fetchall() == (
    [("current",)] if owner == "traffic" else []
  )
  assert not database.in_transaction


def test_writer_batches_fifo_snapshots_off_producer_and_drains(database, monkeypatch):
  monkeypatch.setattr(packet_writer, "BATCH_SECONDS", 10)
  inserts = []
  commits = []

  def trace(sql):
    if sql.lstrip().startswith("INSERT"):
      inserts.append((threading.get_ident(), sql.split()[2]))
    if sql == "COMMIT":
      commits.append(len(inserts))

  def enqueue():
    node = app.NodeState("abc")
    event = {"ts": time.time(), "topic": "abc/packets"}
    payload = {"json": {"nested": []}}
    for i in range(100):
      node.name = event["name"] = event["dedupe_key"] = str(i)
      payload["json"]["nested"][:] = [i]
      app._save_packet("abc/packets", payload, node)
      app._persist_traffic_event(event)
    return threading.get_ident()

  database.set_trace_callback(trace)
  app._start_writer()
  try:
    with ThreadPoolExecutor(max_workers=1) as producers:
      with app.packet_db_lock:
        producer_id = producers.submit(enqueue).result(timeout=3)
        assert not inserts
  finally:
    app._stop_writer()

  assert [table for _, table in inserts] == ["packets", "traffic_events"] * 100
  assert all(worker != producer_id for worker, _ in inserts)
  # Two batches plus at most one initial maintenance transaction.
  assert 2 <= len(commits) <= 3
  assert commits[-1] == 200
  assert max(b - a for a, b in zip([0] + commits, commits)) <= packet_writer.BATCH_SIZE
  with closing(sqlite3.connect(app.PACKET_DB_PATH)) as reader:
    assert reader.execute("SELECT name, payload_json FROM packets ORDER BY id").fetchall() == [
      (str(i), json.dumps({"nested": [i]})) for i in range(100)
    ]
    assert reader.execute("SELECT name, dedupe_key FROM traffic_events ORDER BY id").fetchall() == [
      (str(i), str(i)) for i in range(100)
    ]


def test_queue_counts_uncommitted_rows_and_backpressures_without_dropping(database, monkeypatch):
  monkeypatch.setattr(packet_writer, "QUEUE_CAPACITY", 4)
  monkeypatch.setattr(packet_writer, "BATCH_SIZE", 2)
  reached_capacity = threading.Event()

  def produce():
    for i in range(25):
      if i == 4:
        reached_capacity.set()
      app._persist_traffic_event({"dedupe_key": str(i)})

  app._start_writer()
  with ThreadPoolExecutor(max_workers=1) as producers:
    with app.packet_db_lock:
      producer = producers.submit(produce)
      assert reached_capacity.wait(2)
      with pytest.raises(TimeoutError):
        producer.result(timeout=0.05)
      state = app._writer_health()
      assert state["running"] and not state["healthy"]
      assert state["queue_depth"] == state["queue_capacity"] == 4
    producer.result(timeout=3)
  assert app._flush_writer(timeout=3)
  assert app._writer_health()["queue_depth"] == 0
  assert app._writer_health()["healthy"]
  with app.packet_db_lock:
    assert database.execute("SELECT dedupe_key FROM traffic_events ORDER BY id").fetchall() == [
      (str(i),) for i in range(25)
    ]


def test_failed_batch_rolls_back_retries_in_order_and_reports_no_data(database, monkeypatch, caplog):
  database.execute("""CREATE TRIGGER unavailable BEFORE INSERT ON traffic_events
    BEGIN SELECT RAISE(ABORT, 'restricted-example'); END""")
  monkeypatch.setattr(packet_writer, "BATCH_SECONDS", 10)
  app._start_writer()
  app._save_packet("first", {"text": "restricted-example"}, app.NodeState("abc"))
  app._persist_traffic_event({"dedupe_key": "private-event"})
  try:
    assert not app._flush_writer(timeout=0.25)
    state = app._writer_health()
    assert state["running"] and not state["healthy"]
    assert state["failures"] >= 1 and state["queue_depth"] == 2
    assert state["last_error"] == "IntegrityError"
    for secret in ("restricted-example", "private-event"):
      assert secret not in json.dumps(state) + caplog.text
    with app.packet_db_lock:
      assert not database.in_transaction
      assert not database.execute("SELECT topic FROM packets").fetchall()
    app._save_packet("last", {}, app.NodeState("abc"))
  finally:
    with app.packet_db_lock:
      database.execute("DROP TRIGGER unavailable")
  assert app._flush_writer(timeout=3)
  assert app._writer_health()["healthy"]
  assert app._writer_health()["failures"] >= 1
  assert [row["topic"] for row in app._fetch_packets(10, None)["packets"]] == ["last", "first"]
  with app.packet_db_lock:
    assert database.execute("SELECT dedupe_key FROM traffic_events").fetchall() == [("private-event",)]


@pytest.mark.parametrize("packet_seconds", [0, 7200])
def test_idle_writer_expires_battery_in_bounded_transactions(database, monkeypatch, packet_seconds):
  now = 200000.0
  monkeypatch.setattr(app.time, "time", lambda: now)
  monkeypatch.setattr(app, "PACKET_RETENTION_SECONDS", packet_seconds)
  monkeypatch.setattr(packet_writer, "PURGE_LIMIT", 2)
  monkeypatch.setattr(packet_writer, "PURGE_SECONDS", 0.1)
  seed_battery(now, expired=7)
  cleaned = threading.Event()
  expired_boundary = threading.Event()
  changes = [database.total_changes]

  def trace(sql):
    if sql == "COMMIT":
      changes.append(database.total_changes)
      if changes[-1] - changes[0] == 7:
        cleaned.set()
      if changes[-1] - changes[0] == 8:
        expired_boundary.set()

  database.set_trace_callback(trace)
  app._start_writer()
  assert cleaned.wait(2), "idle cleanup never caught up"
  assert max(b - a for a, b in zip(changes, changes[1:])) <= 2
  with app.packet_db_lock:
    assert database.execute("SELECT dedupe_key FROM batteryinfo_events ORDER BY id").fetchall() == [
      ("retained",), ("boundary",),
    ]
  # Once caught up, advance the wall clock. No write should be needed to wake maintenance.
  now += 1
  assert expired_boundary.wait(2)
  with app.packet_db_lock:
    assert database.execute("SELECT dedupe_key FROM batteryinfo_events").fetchall() == [("retained",)]


def test_callback_dedup_and_sparse_writes_are_visible_without_flush(database, monkeypatch):
  for key, value in {
    "delivery": app.Delivery(), "nodes": {}, "name_cache": {}, "message_times": deque(),
    "message_total": 0, "last_message_at": 0, "BATTERYINFO_ENABLED": False,
    "traffic_events": deque(), "traffic_identity_queue": deque(), "traffic_identity_seen": {},
    "traffic_packets_total": 0, "last_traffic_packet_at": 0.0,
  }.items():
    monkeypatch.setattr(app, key, value)
  app._start_writer()
  message = SimpleNamespace(topic="meshcore/BOS/node/packets", retain=False,
                            payload=b'{"packet_type":"8","route":"F","hash":"ABC123"}')
  app.mqtt_on_message(None, None, message)
  app.mqtt_on_message(None, None, message)
  deadline = time.monotonic() + 2
  while app._writer_health()["queue_depth"] and time.monotonic() < deadline:
    time.sleep(0.01)
  assert app._writer_health()["committed"] == 3
  assert len(app._fetch_packets(10, None)["packets"]) == 2
  with app.packet_db_lock:
    assert database.execute("SELECT dedupe_key FROM traffic_events").fetchall() == [("ABC123|8|F",)]
  app._stop_writer()
  app._close_packet_db()
  app._init_packet_db()
  app._load_traffic_events()
  assert app.traffic_packets_total == 1


def test_shutdown_timeout_keeps_pending_rows_for_retry(database):
  database.execute("""CREATE TRIGGER blocked BEFORE INSERT ON packets
    BEGIN SELECT RAISE(ABORT, 'unavailable'); END""")
  app._start_writer()
  app._save_packet("retained", {}, app.NodeState("abc"))
  try:
    with pytest.raises(TimeoutError):
      app._stop_writer(timeout=0.05)
    assert not app._writer_health()["healthy"]
    assert app._writer_health()["queue_depth"] == 1
  finally:
    with app.packet_db_lock:
      database.execute("DROP TRIGGER blocked")
  app._stop_writer()
  assert database.execute("SELECT topic FROM packets").fetchall() == [("retained",)]


def test_json_escaped_surrogate_cannot_poison_all_later_writes(database):
  payload = app._decode_payload(br'{"name":"sensor\ud800", "hash":"a", "packet_type":8}')
  event = app._extract_packet_event("abc/packets", payload)
  node = app.NodeState("abc", name=event["name"])
  app._save_packet("abc/packets", payload, node)
  app._start_writer()
  app._persist_traffic_event(event)
  app._save_packet("next/status", {}, app.NodeState("next"))
  assert app._flush_writer(timeout=2)
  assert app._writer_health()["failures"] == 0
  with app.packet_db_lock:
    assert database.execute("SELECT name FROM packets ORDER BY id").fetchall() == [(r"sensor\ud800",), (None,)]
    assert database.execute("SELECT name FROM traffic_events").fetchall() == [(r"sensor\ud800",)]


def test_stop_mqtt_can_join_a_callback_blocked_on_storage(database, monkeypatch):
  monkeypatch.setattr(packet_writer, "QUEUE_CAPACITY", 1)
  monkeypatch.setattr(app, "nodes", {})
  monkeypatch.setattr(app, "BATTERYINFO_ENABLED", False)
  app._start_writer()
  done = threading.Event()
  msg = SimpleNamespace(topic="meshcore/TEST/one/packets", retain=False,
                        payload=b'{"packet_type":2,"hash":"shutdown-test"}')
  def deliver():
    app.mqtt_on_message(None, None, msg)
    done.set()
  def join():
    assert done.wait(1), "network loop still blocked on a full writer during shutdown"
  monkeypatch.setattr(app, "mqtt_client", SimpleNamespace(disconnect=lambda: None, loop_stop=join))
  thread = threading.Thread(target=deliver, daemon=True)
  try:
    with app.packet_db_lock:
      thread.start()
      with app._writer.changed:
        assert app._writer.changed.wait_for(lambda: len(app._writer.rows) == 1, timeout=1)
      app.stop_mqtt()
  finally:
    thread.join(timeout=3)
  app._stop_writer()
  assert database.execute("SELECT count(*) FROM packets").fetchone()[0] == 1
  assert database.execute("SELECT count(*) FROM traffic_events").fetchone()[0] == 1
