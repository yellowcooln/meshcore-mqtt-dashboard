import hashlib
import json
import time
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

import app as dashboard_app


def test_infer_role_from_status_payload_observer_like_sources():
  payload = {
    "model": "Generic ESP32",
    "client_version": "meshcore-dev/meshcore-ha:2.4.0",
    "firmware_version": "v1.14.0",
    "origin": "MNK-observer",
    "status": "online",
  }

  role = dashboard_app._infer_role_from_payload(
    "meshcore/BOS/node-a/status",
    payload,
  )

  assert role is None


def test_infer_role_from_status_payload_repeater_like_sources():
  payload = {
    "model": "PyMC-Repeater",
    "client_version": "pyMC_repeater/1.0.8.dev48",
    "origin": "YC-Work-Repeater",
    "status": "online",
  }

  role = dashboard_app._infer_role_from_payload(
    "meshcore/BOS/node-b/status",
    payload,
  )

  assert role == "repeater"


def test_mqtt_uploader_is_not_a_room_server(client):
  node = dashboard_app._update_node(
    "meshcore/BOS/node-c/status",
    {
      "text": "",
      "json": {
        "origin_id": "node-c",
        "origin": "South Plymouth MQTT",
        "model": "Heltec V4 OLED",
        "client_version": "meshcoretomqtt/1.0.8.0-e52c5ed",
        "status": "online",
      },
    },
  )

  assert (node.role, node.role_source) == (None, None)


def update(key="node", suffix="status", **data):
  return dashboard_app._update_node(f"meshcore/TEST/{key}/{suffix}", {
    "json": {"origin_id": key, **data}, "text": "",
  })


@pytest.mark.parametrize("label", ["MQTT", "Observer", "Bridge", "Server", "Gateway", "Home Assistant",
                                   "Repeater Hill", "Bedroom", "Relay", "Phone", "Room", "router"])
def test_names_and_broker_labels_are_not_roles(client, label):
  node = update(key=label, origin=label, vendor=label, repeat="off")
  assert (node.role, node.role_source) == (None, None)


@pytest.mark.parametrize("value", [True, False, 1.5, "0", 5, "observer", "gateway", "unknown", "role", "mqtt"])
def test_invalid_or_non_device_roles_are_not_displayed(client, value):
  assert update(role=value).role is None


@pytest.mark.parametrize("value,expected", [(1, "companion"), ("2", "repeater"), (3, "room"), (4, "sensor"),
                                            ("Room Server", "room"), ("room_server", "room"), ("chat", "companion")])
def test_explicit_device_role_survives_weaker_updates(client, value, expected):
  node = update(status={"deviceRole": value}, origin="Observer")
  assert (node.role, node.role_source) == (expected, "payload")
  update(suffix="packets", role="room", message={"role": "repeater"}, origin="Bridge")
  update(client_version="openhop_repeater/1.0.0", model="openHop-Repeater")
  assert (node.role, node.role_source) == (expected, "payload")
  update(nodeRole="sensor")
  assert (node.role, node.role_source) == ("sensor", "payload")


def test_unrelated_metadata_cannot_claim_uploader_role(client):
  assert update(suffix="packets", role="room", deviceRoleName="repeater").role is None
  assert update(message={"role": "room"}, data={"role": "repeater"}, device={"id":"other", "role":"room"}).role is None
  assert update(key="aa" * 32, origin_id="bb" * 32, role="room").role is None
  assert update(model="Generic", client_version="custom-repeater-bridge").role is None


def test_recognized_uploader_and_override_precedence(tmp_path, monkeypatch):
  monkeypatch.setattr(dashboard_app, "nodes", {})
  monkeypatch.setattr(dashboard_app, "role_overrides", {})
  key = "af" * 32
  node = update(key, client_version="openhop_repeater/1.0", origin="MQTT", repeat="off")
  assert (node.role, node.role_source) == ("repeater", "payload_hint")
  update(key, role="companion")
  assert (node.role, node.role_source) == ("companion", "payload")
  path = tmp_path / "roles.json"
  path.write_text('{"' + key.upper() + '": "Custom station"}')
  monkeypatch.setattr(dashboard_app, "ROLE_OVERRIDES_FILE", str(path))
  monkeypatch.setattr(dashboard_app, "role_overrides", dashboard_app._load_role_overrides())
  update(key, role=3)
  assert (node.role, node.role_source) == ("custom station", "override")


def advert(secret, kind, stamp, path="1141cafe"):
  prefix = secret.public_key().public_bytes_raw() + stamp.to_bytes(4, "little")
  info = bytes([0x80 | kind]) + b"Mesh observer"
  body = prefix + secret.sign(prefix + info) + info
  return {"raw": path + body.hex(), "packet_type": "4", "direction": "rx",
          "hash": hashlib.sha256(b"\x04" + body).hexdigest()[:16]}


def receive(packet, reporter="ee" * 32):
  data = json.dumps({"origin_id": reporter, **packet}).encode()
  dashboard_app._ingest(SimpleNamespace(topic=f"meshcore/BOS/{reporter}/packets",
                                        payload=data, retain=False))


def test_signed_advert_updates_only_the_exact_node_without_touching_presence(client, monkeypatch):
  secret = Ed25519PrivateKey.generate()
  key = secret.public_key().public_bytes_raw().hex()
  now = int(time.time())
  node = update(key.upper(), origin="North MQTT")
  last = (node.last_seen, node.message_count)
  forwarded = []
  monkeypatch.setattr(dashboard_app, "_queue_broadcast", forwarded.append)
  monkeypatch.setattr(dashboard_app.delivery, "interested", lambda *a, **kw: True)
  receive(advert(secret, 2, now - 3))
  assert (node.role, node.role_source) == ("repeater", "signed_advert")
  assert (node.last_seen, node.message_count) == last
  assert dashboard_app.nodes["ee" * 32].role is None
  assert any(e.get("node", {}).get("node_id") == key.upper() and
             e["node"]["role"] == "repeater" for e in forwarded)
  receive(advert(secret, 3, now - 60))
  assert node.role == "repeater"
  receive(advert(secret, 3, now - 1, path="100001000281010203"))
  assert node.role == "room"
  update(key.upper(), role="companion")
  receive(advert(secret, 2, now))
  assert (node.role, node.role_source) == ("companion", "payload")


def test_advert_before_status_does_not_create_presence_and_expires(client, monkeypatch):
  secret = Ed25519PrivateKey.generate()
  key = secret.public_key().public_bytes_raw().hex()
  now = int(time.time())
  monkeypatch.setattr(dashboard_app, "PACKET_RETENTION_SECONDS", 7200)
  receive(advert(secret, 4, now - 7198))
  assert key not in dashboard_app.nodes
  assert update(key[:10]).role is None
  node = update(key, model="PyMC-Repeater")
  assert (node.role, node.role_source) == ("sensor", "signed_advert")
  monkeypatch.setattr(dashboard_app, "time", SimpleNamespace(time=lambda: now + 3))
  dashboard_app._collect_updates(True, False)
  assert (node.role, node.role_source) == ("repeater", "payload_hint")


def test_invalid_unsupported_and_stale_adverts_never_claim_a_role(client):
  secret = Ed25519PrivateKey.generate()
  key = secret.public_key().public_bytes_raw().hex()
  now = int(time.time())
  item = advert(secret, 2, now)
  bad = item["raw"][:-2] + "ee"
  node = update(key)
  for packet in (dict(item, hash="00" * 8), dict(item, hash="not-a-hash"),
                 dict(item, raw=bad, hash=None), dict(item, packet_type="5"),
                 advert(secret, 5, now), advert(secret, 3, now - 86410),
                 advert(secret, 3, now + 3600), advert(secret, 2, now, path="11c0")):
    receive(packet)
    assert node.role is None
  receive(dict(item, hash=None, raw=item["raw"].upper()))
  assert node.role == "repeater"


def test_role_fields_cannot_leak_into_unqualified_detail_values(client):
  node = update(role="observer", nodeRole="not a role", deviceRole=True, deviceRoleName="mqtt")
  assert not set(dashboard_app.ROLE_KEYS).intersection(node.details)


def test_restart_revalidates_retained_adverts_not_historical_role_guesses(tmp_path, monkeypatch):
  app = dashboard_app
  monkeypatch.setattr(app, "start_mqtt", lambda: None)
  monkeypatch.setattr(app, "stop_mqtt", lambda: None)
  monkeypatch.setattr(app, "PACKET_DB_PATH", str(tmp_path / "packets.db"))
  monkeypatch.setattr(app, "ROLE_OVERRIDES_FILE", "")
  monkeypatch.setattr(app, "PACKET_RETENTION_SECONDS", 7200)
  monkeypatch.setattr(app, "BATTERYINFO_ENABLED", False)
  monkeypatch.setattr(app, "packet_db", None)
  monkeypatch.setattr(app, "nodes", {})
  monkeypatch.setattr(app, "name_cache", {})
  secret = Ed25519PrivateKey.generate()
  key = secret.public_key().public_bytes_raw().hex()
  now = int(time.time())
  with TestClient(app.app):
    receive(advert(secret, 2, now - 2))
    receive(advert(secret, 3, now - 300))  # older replay received last
    deadline = time.monotonic() + 6
    while True:
      with app.packet_db_lock:
        if app.packet_db.execute("SELECT count(*) FROM traffic_observations WHERE sender=?", (key,)).fetchone()[0] == 2:
          break
      assert time.monotonic() < deadline
      time.sleep(.05)
  app.nodes.clear()
  with TestClient(app.app):
    assert not app.nodes
    assert update("ee" * 32).role is None
    assert update(key).role == "repeater"
    with app.packet_db_lock, app.packet_db as db:
      db.execute("UPDATE packets SET role='room', payload_json='{}'")
  app.nodes.clear()
  with TestClient(app.app):
    assert update(key).role is None
