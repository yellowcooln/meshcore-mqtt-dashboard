"""Synthetic neighbor reports, with the real normalization, storage and public API."""
from datetime import datetime, timezone
import asyncio
import json
import sqlite3
from types import SimpleNamespace

import pytest

import app
import neighbor_history as nh


A, B, C = (pair * 32 for pair in ("a1", "b2", "c3"))
START = 1_767_225_600.125


def report(at, peers, scopes="North"):
  payload = {
    "timestamp": datetime.fromtimestamp(at, timezone.utc).isoformat(),
    "origin_id": A.upper(), "origin": "not-a-history-field", "self": {"scopes": scopes},
    "neighbors": [{"pubkey": key.upper(), "snr": snr, "scopes": scope,
                   "heard_secs_ago": 45, "status": "timeout"} for key, snr, scope in peers],
    "unrelated": "private-fixture",
  }
  return app._normalize_neighbors_snapshot(f"meshcore/TEST/{A}/neighbors", payload, at + 10)


@pytest.fixture
def history(client, monkeypatch, tmp_path):
  with sqlite3.connect(tmp_path / "fixture.db", check_same_thread=False) as db:
    monkeypatch.setattr(app, "packet_db", db)
    monkeypatch.setattr(app, "PACKET_RETENTION_SECONDS", 0)
    monkeypatch.setattr(app, "DASH_API_TOKEN", "protected-fixture")
    monkeypatch.setattr(app.time, "time", lambda: START + 100)
    app._ensure_neighbor_snapshots_table()
    yield client
  db.close()


def test_public_changes_follow_accepted_reports_and_tombstone(history):
  first = report(START, [(B, 2.5, "*, East"), (C, -3, "West")])
  assert app._store_neighbor_snapshot(first)
  assert app._store_neighbor_snapshot(report(START + 1, [(B, 7, "East")], "South"))
  app.neighbor_snapshots.clear()
  app._load_neighbor_snapshots()
  assert not app._store_neighbor_snapshot(first)
  replay = dict(app.neighbor_snapshots[A], received_at=START + 50)
  app._store_neighbor_snapshot(replay)
  assert app._store_neighbor_snapshot(report(START + 2, [(B, 6, "East"), (C, 0, "")], "South"))
  for retain in (False, True):
    app.mqtt_on_message(None, None, SimpleNamespace(topic=first["topic"], payload=b"", retain=retain))
  app._load_neighbor_snapshots()
  assert app._build_neighbors_topology()["links"] == []
  assert history.get("/neighbors/data").status_code == 401
  response = history.get("/neighbors/history")
  assert response.status_code == 200
  for excluded in ("not-a-history-field", "meshcore/", "private-fixture", "protected-fixture",
                   "payload", "source_timestamp", "topic", "received_at"):
    assert excluded not in response.text
  data = response.json()
  assert data["enabled"] and not data["truncated"]
  assert data["retention_seconds"] == 604800
  rows = data["events"]
  assert {r["observer_id"] for r in rows} == {A}
  headers = [r for r in rows if not r["neighbor_id"]]
  assert [(r["at"], r["neighbor_count"]) for r in headers] == [
    (START, 2), (START + 1, 1), (START + 2, 2), (START + 100, None)]
  assert headers[-1]["kind"] == "removed"
  assert headers[1]["scopes"] == {"before": ["North"], "after": ["South"]}
  b = [r for r in rows if r["neighbor_id"] == B]
  assert [r["snr"] for r in b] == [2.5, 7, 6, None]
  assert b[0]["heard_at"] == START - 45
  assert b[1]["scopes"] == {"before": ["*", "East"], "after": ["East"]}
  assert [r["kind"] for r in rows if r["neighbor_id"] == C] == [
    "baseline", "dropped", "added", "dropped"]


def test_indexed_public_selection_limits_and_truncation(history):
  for offset in range(6):
    app._store_neighbor_snapshot(report(START + offset, [(B, offset, "East"), (C, -2, "West")]))
  url = "/neighbors/history"
  data = history.get(url, params={"node": B, "limit": 3}).json()
  assert data["limit"] == 3 and data["truncated"]
  assert [row["snr"] for row in data["events"]] == [3, 4, 5]
  assert data["first_at"] == START + 3 and data["last_at"] == START + 5
  link = history.get(url, params={"node": A, "peer": B}).json()
  assert len(link["events"]) == 12  # The specific direction plus its observer counts.
  assert {row["neighbor_id"] for row in link["events"]} == {None, B}
  for query in ({"node": "bad"}, {"peer": A}, {"node": A, "peer": "xx"},
                {"limit": 0}, {"limit": 513}):
    assert history.get(url, params=query).status_code == 422


def test_observation_failure_rolls_back_latest_and_memory(history):
  initial = report(START, [(B, 3, "East")])
  app._store_neighbor_snapshot(initial)
  app.packet_db.execute("""
    CREATE TRIGGER reject_drops BEFORE INSERT ON neighbor_history WHEN NEW.kind='dropped'
    BEGIN SELECT RAISE(ABORT, 'test failure'); END
  """)
  for change in (lambda: app._store_neighbor_snapshot(report(START + 1, [])),
                 lambda: app._delete_neighbor_snapshot(A)):
    with pytest.raises(sqlite3.IntegrityError):
      change()
    assert app.neighbor_snapshots[A] == initial
    app.neighbor_snapshots.clear()
    app._load_neighbor_snapshots()
    assert app.neighbor_snapshots[A] == initial
    assert len(history.get("/neighbors/history").json()["events"]) == 2


def test_history_off_and_config_bounds_do_not_disable_latest(history, monkeypatch):
  assert [nh.retention(value) for value in ("0", "300", "-1", "bad", "999999999")] == [
    0, 300, 0, 604800, 2592000]
  monkeypatch.setattr(nh, "NEIGHBOR_HISTORY_SECONDS", 0)
  assert app._store_neighbor_snapshot(report(START, []))
  assert not history.get("/neighbors/history").json()["enabled"]
  assert not app.packet_db.execute("SELECT 1 FROM neighbor_history").fetchall()
  app.neighbor_snapshots.clear()
  app._load_neighbor_snapshots()
  assert A in app.neighbor_snapshots


def test_expire_quietly_at_source_boundary_without_expiring_latest(history, monkeypatch):
  monkeypatch.setattr(nh, "NEIGHBOR_HISTORY_SECONDS", 100)
  app._store_neighbor_snapshot(report(START - 1, []))
  assert not app.packet_db.execute("SELECT 1 FROM neighbor_history").fetchall()
  app._store_neighbor_snapshot(report(START, []))
  assert history.get("/neighbors/history").json()["first_at"] == START

  async def quiet():
    async with nh.maintenance(app.packet_db, app.packet_db_lock, interval=0.01):
      monkeypatch.setattr(app.time, "time", lambda: START + 100.01)
      async with asyncio.timeout(2):
        while True:
          await asyncio.sleep(0.02)
          with app.packet_db_lock:
            if not app.packet_db.execute("SELECT 1 FROM neighbor_history").fetchone():
              break
  asyncio.run(quiet())
  assert A in app.neighbor_snapshots
  assert history.get("/neighbors/history").json()["events"] == []


def test_storage_ceiling_is_separate_from_query_limit(history, monkeypatch):
  monkeypatch.setattr(nh, "MAX_ROWS", 5)
  for offset in range(10):
    app._store_neighbor_snapshot(report(START + offset, []))
  data = history.get("/neighbors/history").json()
  assert len(data["events"]) == data["storage_limit"] == 5
  assert data["first_at"] == START + 5


def test_retained_replay_without_source_clock_is_not_another_sample(history, monkeypatch):
  msg = SimpleNamespace(topic=f"meshcore/TEST/{A}/neighbors", retain=True, payload=json.dumps({
    "origin_id": A, "neighbors": [{"pubkey": B, "snr": -2, "heard_secs_ago": 1}],
  }).encode())
  app.mqtt_on_message(None, None, msg)
  app.neighbor_snapshots.clear()
  app._load_neighbor_snapshots()
  monkeypatch.setattr(app.time, "time", lambda: START + 110)
  app.mqtt_on_message(None, None, msg)
  assert len(history.get("/neighbors/history").json()["events"]) == 2
  # A fresh live measurement is still a sample even if the values are unchanged.
  msg.retain = False
  monkeypatch.setattr(app.time, "time", lambda: START + 120)
  app.mqtt_on_message(None, None, msg)
  assert len(history.get("/neighbors/history").json()["events"]) == 4


def test_changed_scopes_are_safe_for_json_and_query_controls(history):
  app._store_neighbor_snapshot(report(START, [(B, -1, "East")]))
  app._store_neighbor_snapshot(report(START + 1, [(B, -1, "\ud810North")]))
  rows = history.get("/neighbors/history").json()["events"]
  assert rows[-1]["scopes"]["after"] == ["?North"]


def test_first_upgrade_seeds_only_in_window_stored_baselines(history):
  # The operator has latest snapshots but no pre-upgrade history. Never
  # invent earlier sightings or treat the original table as link changes.
  with app.packet_db as db:
    db.execute("DROP TABLE neighbor_history")
    for key, age in ((A, 0), (C, 604801)):
      entry = dict(report(START-age, [(B, -2.5, "East")]), observer_id=key)
      db.execute("""INSERT INTO neighbor_snapshots(observer_id, received_at, topic, payload_json)
        VALUES (?,?,?,?)""", (key, entry["received_at"], entry["topic"], json.dumps(entry)))
  for _ in range(2):
    app._ensure_neighbor_snapshots_table()
    app._load_neighbor_snapshots()
    response = history.get("/neighbors/history")
    rows = response.json()["events"]
    assert [(r["at"], r["kind"], r["neighbor_count"]) for r in rows] == [
      (START, "report", 1), (START, "baseline", None)]
    assert response.headers["cache-control"] == "no-store"
    assert C in app.neighbor_snapshots


def test_history_rejects_short_binary_identity_disguised_as_64_characters(history):
  assert app._normalize_pubkey("ab  " + "aa" * 30) is None
