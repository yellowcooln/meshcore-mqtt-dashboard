"""Retained traffic metadata, computed without touching the MQTT read loop."""
import json
import sqlite3
import time
from contextlib import closing
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import app


A, B = "ab" * 32, "cd" * 32
HASH = "0123456789ABCDEF"


def row(key=A, digest=HASH, kind="2", **fields):
  return {"origin_id": key, "origin": "Test uplink", "route": "F", "packet_type": kind,
          "direction": "rx", "hash": digest, **fields}


@pytest.fixture
def site(tmp_path, monkeypatch):
  monkeypatch.setattr(app, "start_mqtt", lambda: None)
  monkeypatch.setattr(app, "stop_mqtt", lambda: None)
  monkeypatch.setattr(app, "PACKET_DB_PATH", str(tmp_path / "packets.db"))
  monkeypatch.setattr(app, "PACKET_RETENTION_SECONDS", 7200)
  monkeypatch.setattr(app, "TRAFFIC_HISTORY_SECONDS", 7200)
  monkeypatch.setattr(app, "DASH_API_TOKEN", "private-test")
  monkeypatch.setattr(app, "BATTERYINFO_ENABLED", False)
  monkeypatch.setattr(app, "packet_db", None)
  monkeypatch.setattr(app, "nodes", {})
  monkeypatch.setattr(app, "name_cache", {})
  monkeypatch.setattr(app, "neighbor_snapshots", {})
  return TestClient(app.app)


def send(payload, key=A):
  msg = SimpleNamespace(topic=f"meshcore/BOS/{key}/packets", retain=False,
                        payload=json.dumps(payload).encode())
  app._ingest(msg)


def ready(client, count, seconds=300):
  deadline = time.monotonic() + 6
  while True:
    response = client.get("/traffic/window", params={"seconds": seconds})
    assert response.status_code == 200, response.text
    data = response.json()
    if not data.get("indexing") and data["current"]["observations"] == count:
      return data
    assert time.monotonic() < deadline, data.get("current")
    time.sleep(0.04)


def test_window_isolates_receiver_from_origin_and_counts_paths(site):
  with site as client:
    send(row(raw="090101223344"))
    send(row(key=B, digest=HASH.lower(), raw="090102223344"), B)
    send(row(key=B, digest=HASH.lower(), raw="090103223344"), B)
    send(row(digest="fedcba9876543210", kind=0, direction="tx", route="D"))
    assert client.get("/packets").status_code == 401
    data = ready(client, 4)
    current = data["current"]
    assert current["observations"] == 4 and current["unique"] == 2
    assert current["repeated"] == 2 and current["observers"] == 2
    assert current["rx"] == 3 and current["tx"] == 1
    assert current["multi_observer"] == 1 and current["multi_percent"] == 50
    assert current["avg_observations"] == 2 and current["types"] == {"Request": 1, "Direct message": 1}
    assert current["top_originators"] == [] and current["attributed"] == 0
    assert {item["node_id"]: item["packets"] for item in current["top_observers"]} == {A: 2, B: 2}
    assert current["route_counts"] == {"flood": 1, "direct": 1, "other": 0}
    assert data["seconds"] == 300 and data["retention_seconds"] == 7200
    assert data["previous"] is None and data["complete"] is False
    assert sum(item["total"] for item in data["traffic"]["history"]) == 2
    assert data["traffic"]["unique_packets_total"] == 2


def test_interval_pages_cover_all_observations_and_never_serialize_bodies(site):
  with site as client:
    for i in range(271):
      send(row(kind=str(i % 12), digest=f"{i:016X}", raw="not-in-browser", ip="10.9.8.7",
               direction="tx" if i % 2 else "rx", secret="sensitive-value"))
    data = ready(client, 271)
    params = {"start": data["start"], "end": data["end"], "limit": 80}
    ids = []
    while True:
      res = client.get("/traffic/interval", params=params)
      assert res.status_code == 200 and res.headers["cache-control"] == "no-store"
      for private in ("not-in-browser", "sensitive-value", "10.9.8.7", "payload_json", "payload_text"):
        assert private not in res.text
      page = res.json()
      assert page["current"] == data["current"]
      assert len(page["current"]["types"]) == 12
      assert page["current"]["rx"] == 136 and page["current"]["tx"] == 135
      assert 0 < len(page["packets"]) <= 80
      for item in page["packets"]:
        assert item["hash"] == f"{item['id']-1:016x}"
        assert set(item) == {"id", "ts", "node_id", "name", "hash", "originator", "direction", "type", "route"}
        ids.append(item["id"])
      if page["next_before"] is None:
        break
      params.update(before=page["next_before"], through=page["through"])
      assert len(ids) <= 271
    assert ids == list(range(271, 0, -1))


def test_retained_window_and_ranges_fail_closed(site):
  with site as client:
    for seconds in (300, 900, 3600, 21600, 43200, 86400, 0):
      data = ready(client, 0, seconds)
      assert data["seconds"] == min(7200, seconds or 7200)
      assert data["current"]["unique"] == 0 and data["current"]["avg_observations"] == 0
      assert len(data["traffic"]["history"]) <= 240
    assert client.get("/traffic/window?seconds=333").status_code == 422
    for query in ("start=1&end=3602", "start=2&end=2", "start=2&end=1", "start=0&end=inf",
                  "start=0&end=1&limit=201", "start=0&end=1&before=0"):
      assert client.get("/traffic/interval?" + query).status_code == 422


def test_retention_disabled_disables_detail(site, monkeypatch):
  monkeypatch.setattr(app, "PACKET_RETENTION_SECONDS", 0)
  with site as client:
    assert client.get("/traffic/window").json()["enabled"] is False
    assert client.get("/traffic/interval?start=1&end=2").json()["enabled"] is False


def test_only_signed_advert_keys_are_originators(site):
  from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
  import hashlib

  secret = Ed25519PrivateKey.generate()
  public = secret.public_key().public_bytes_raw()
  prefix = public + int(time.time()).to_bytes(4, "little")
  info = bytes([0x82]) + b"Relay"
  advert = prefix + secret.sign(prefix + info) + info
  digest = hashlib.sha256(b"\x04" + advert).hexdigest()[:16]
  with site as client:
    # Two-byte hashes; the second observer reports a transport flood with
    # three-byte hashes, a different path and no precomputed packet hash.
    send(row(digest=digest, kind=4, raw="1141cafe" + advert.hex()))
    send(row(key=B, digest=None, kind="4", raw="100001000281010203" + advert.hex()), B)
    for i, raw in enumerate(("1100" + advert.hex()[:-2] + "ff", "11c0" + advert.hex(),
                             "1100" + "00" * 104, "0900" + advert.hex(), "11", "not-a-frame")):
      send(row(kind=4, digest=f"{i:016x}", raw=raw, public_key=A, sender_id=B))
    send(row(kind="5", sender_id=B, origin_id=B))
    window = ready(client, 9)
    s = window["current"]
    assert s["attributed"] == 1 and s["unique"] == 8 and s["multi_observer"] == 1
    assert s["top_originators"][0]["node_id"] == public.hex()
    assert s["top_originators"][0]["packets"] == 1
    rows = client.get("/traffic/interval", params={"start": window["start"], "end": window["end"]}).json()["packets"]
    assert [r["originator"] for r in rows] == [None] * 7 + [public.hex()] * 2
    assert rows[-2]["hash"] is None  # Never turn a derived identity into an external link.
    assert rows[0]["node_id"] == A


def test_anonymous_and_unknown_observations_are_not_merged_without_evidence(site):
  with site as client:
    for _ in range(3):
      send(row(kind="13", digest=None, direction="unrecognized", raw=None))
    send(row(kind="3", digest=None, raw="0d01aabbcc"))
    send(row(kind="3", digest="", raw="0d01febbcc"))
    data = ready(client, 5)["current"]
    assert data["unique"] == 4 and data["repeated"] == 1
    assert data["multi_observer"] == 0 and data["unknown"] == 3
    assert data["types"] == {"Other": 3, "Acknowledgement": 1}


def test_restart_indexes_existing_packets_compares_windows_and_skips_replays(site):
  # A pre-upgrade database: no analytics tables yet.
  now = time.time()
  with closing(sqlite3.connect(app.PACKET_DB_PATH)) as db, db:
    db.execute("""CREATE TABLE packets (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL,
      topic TEXT, node_id TEXT, name TEXT, role TEXT, payload_text TEXT, payload_json TEXT)""")
    for i, age in enumerate([8000, 700, 500, 400, 250, 249, 100, 100]):
      db.execute("INSERT INTO packets (ts,topic,node_id,name,payload_json) VALUES (?,?,?,?,?)",
                 (now - age, f"meshcore/TEST/{A}/packets", A, "Station", json.dumps(row(digest=f"{i:016x}"))))
  for _ in range(2):
    with site as client:
      data = ready(client, 4)
      assert data["complete"] and data["previous"]["unique"] == 2
      assert data["current"]["unique"] == 4 and data["traffic"]["bucket_seconds"] < 30
      assert data["traffic"]["top_talkers"][0]["share"] == 100.0
      assert data["traffic"]["top_talkers"][0]["route_lead"] == "flood"
      assert data["traffic"]["top_talkers"][0]["payload_lead"] == "message"
      assert client.get("/traffic/window?seconds=900").json()["previous"] is None
      assert ready(client, 7, 0)["previous"] is None
      params = {"start": now - 200, "end": now, "limit": 1}
      page = client.get("/traffic/interval", params=params).json()
      assert page["packets"][0]["id"] == 8 and page["current"]["unique"] == 2
      params.update(before=page["next_before"], through=page["through"])
      page = client.get("/traffic/interval", params=params).json()
      assert page["packets"][0]["id"] == 7 and page["next_before"] is None
      health = client.get("/health").json()["traffic_index"]
      assert health["enabled"] and health["running"] and not health["indexing"]
      assert health["last_error"] is None
    assert not app.app.state.insights.worker.is_alive()
  with closing(sqlite3.connect(app.PACKET_DB_PATH)) as db:
    assert db.execute("SELECT count(*) FROM traffic_observations").fetchone() == (7,)


@pytest.mark.parametrize("seconds", [0, 3600])
def test_window_coverage_is_from_the_same_snapshot_as_the_counts(site, monkeypatch, seconds):
  # Force a retention-boundary advance between the first SELECT and the
  # comparison. Full retention affects completeness; half affects the baseline.
  with site as client:
    index = app.app.state.insights
    index.close()  # control the timing of the next WAL commit
    index.indexing = False
    def advance(cutoff):
      with app.packet_db_lock, app.packet_db as db:
        db.execute("UPDATE observation_cursor SET coverage=? WHERE singleton=1", (cutoff,))
      index.coverage = cutoff

    advance(time.time() - index.retention)
    original = app.traffic_insights._summary
    def summarize(db, start, end, bins=None):
      result = original(db, start, end, bins)
      if bins is not None:
        advance(end - index.retention + 1)
      return result

    monkeypatch.setattr(app.traffic_insights, "_summary", summarize)
    result = client.get("/traffic/window", params={"seconds": seconds}).json()
    assert result["complete"]
    if seconds:
      assert result["previous"] is not None
    else:
      assert result["previous"] is None


def test_window_reads_are_shared_and_nonblocking(site, monkeypatch):
  with site as client:
    send(row())
    ready(client, 1)
    index = app.app.state.insights
    original = index.read
    reads = []
    def track():
      reads.append(1)
      return original()
    monkeypatch.setattr(index, "read", track)
    with app.packet_db_lock:
      for _ in range(3):
        assert client.get("/traffic/window?seconds=900").json()["current"]["unique"] == 1
    assert len(reads) == 1


def test_malformed_metadata_cannot_pin_index_checkpoint(site):
  with site as client:
    with app.packet_db_lock, app.packet_db as db:
      db.executemany("INSERT INTO packets(ts,topic,node_id,name,payload_json) VALUES (?,?,?,?,?)", [
        (time.time()-6, "meshcore/X/old/packets", "old", None, "broken"),
        (time.time()-5, f"meshcore/X/{A}/packets", A, b"old", json.dumps(row())),
        (time.time()-4, "meshcore/X/ignored/status", A, None, json.dumps(row())),
        (time.time()-3, f"meshcore/X/{B}/packets", B, "New", json.dumps(row(key=B))),
      ])
    data = ready(client, 2)
    assert data["current"]["unique"] == 1
    assert data["current"]["observers"] == 2
    assert client.get("/health").json()["traffic_index"]["last_error"] is None


def test_details_do_not_serve_expired_rows_or_out_of_scope_cursor(site):
  with site as client:
    send(row())
    data = ready(client, 1)
    now = data["end"]
    assert client.get("/traffic/interval", params={"start": now-8500, "end": now-8000}).status_code == 410
    params = {"start": now-50, "end": now, "before": 777}
    assert client.get("/traffic/interval", params=params).status_code == 410
    assert client.get("/traffic/interval", params={**params, "before": 10**40}).status_code == 422
    index = app.app.state.insights
    with index.readers, index.readers:
      assert client.get("/traffic/window?seconds=3600").status_code == 503
      assert client.get("/traffic/interval", params=params).status_code == 503
    assert client.get("/traffic/window?seconds=3600").status_code == 200


def test_interval_watermark_excludes_late_commits_within_the_same_range(site):
  with site as client:
    now = time.time()
    def add(n, ts):
      with app.packet_db_lock, app.packet_db as db:
        db.execute("INSERT INTO packets(ts,topic,node_id,name,payload_json) VALUES (?,?,?,?,?)",
                   (ts, f"meshcore/TEST/{A}/packets", A, "Station", json.dumps(row(digest=f"{n:016x}"))))
    for n in range(51):
      add(n, now - 60 + n)
    ready(client, 51)
    bounds = {"start": now - 90, "end": now, "limit": 50}
    first = client.get("/traffic/interval", params=bounds).json()
    add(51, now - 1)
    add(52, now - 80)
    deadline = time.monotonic() + 4
    while client.get("/traffic/interval", params=bounds).json()["current"]["observations"] < 53:
      assert time.monotonic() < deadline
      time.sleep(.05)
    page = {**bounds, "before": first["next_before"], "through": first.get("through", 51)}
    second = client.get("/traffic/interval", params=page).json()
    assert second["current"] == first["current"]
    assert second["through"] == first["through"] == 51
    assert second["next_before"] is None
    assert [r["id"] for r in first["packets"] + second["packets"]] == list(range(51, 0, -1))
    assert client.get("/traffic/interval", params={**page, "through": 1}).status_code == 410


def test_frame_checks_preserve_uploads_and_unique_counts(site):
  with site as client:
    for raw in ("29002301020304", "29002301020304", "29001301", "2900ff1122",
                "29c000", "2996" + "aa" * 66 + "2301020304", "zz", "2901aa", None):
      send(row(kind=10, raw=raw))
    send(row(kind=6, raw="1900" + "ab" * 19))
    send(row(kind=8, raw="2100" + "cd" * 20))
    current = ready(client, 11)["current"]
    assert current["types"] == {"Multipart": 1, "Group data": 1, "Path": 1}
    assert current["frames"] == {"multi_ack": 2, "multipart_other": 1, "malformed": 4,
                                 "oversized_path": 1, "unavailable": 1, "group_data": 1, "path": 1}
    assert current["ack_remaining"] == {"2": 2}


def test_raw_frame_boundaries():
  from traffic_insights import _inspect_frame
  assert _inspect_frame(10, "280102030460" + "00" * 64 + "0301020304")[2] == "ack:0"
  assert _inspect_frame(10, "2900f301020304")[2] == "ack:15"
  assert _inspect_frame(5, "190001")[2] == "type_mismatch"
  assert _inspect_frame(5, "550001")[2] == "unsupported"
  assert _inspect_frame(6, "190001")[2] == "malformed"
  assert _inspect_frame(8, "21001234")[2] == "malformed"
  assert _inspect_frame(5, "15" + "00" * 800)[2] == "unsupported"


def test_upgrade_existing_index_replays_checks_once_and_cleans_up(site):
  with site as client:
    send(row(kind=10, raw="2900F301020304"))
    send(row(kind=10, raw="29000301020304"))
    initial = ready(client, 2)["current"]
    assert initial["ack_remaining"] == {"0": 1, "15": 1}
    assert initial["unique"] == 1
  # Model the previous release: populated index and cursor, no frame checks.
  with closing(sqlite3.connect(app.PACKET_DB_PATH)) as db, db:
    db.execute("DROP TRIGGER purge_frame_check")
    db.execute("DROP TABLE frame_checks")
    assert db.execute("SELECT last_id FROM observation_cursor").fetchone()[0] >= 2
  for _ in range(2):
    with site as client:
      assert ready(client, 2)["current"] == initial
  with closing(sqlite3.connect(app.PACKET_DB_PATH)) as db, db:
    assert db.execute("SELECT COUNT(*) FROM frame_checks").fetchone() == (2,)
    db.execute("DELETE FROM traffic_observations WHERE id=(SELECT MIN(id) FROM traffic_observations)")
    assert db.execute("SELECT COUNT(*) FROM frame_checks").fetchone() == (1,)
