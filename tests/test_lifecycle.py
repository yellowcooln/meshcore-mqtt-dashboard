from types import SimpleNamespace

from fastapi.testclient import TestClient

import app as dashboard


def test_health_and_shutdown_follow_lifespan(monkeypatch):
  mqtt = SimpleNamespace(is_connected=lambda: True, _thread=SimpleNamespace(is_alive=lambda: True))
  monkeypatch.setattr(dashboard, "mqtt_client", mqtt)
  monkeypatch.setattr(dashboard, "PACKET_DB_PATH", "")
  monkeypatch.setattr(dashboard, "start_mqtt", lambda: None)
  monkeypatch.setattr(dashboard, "stop_mqtt", lambda: None)
  for _ in range(2):
    with TestClient(dashboard.app) as c:
      task = dashboard.app.state.broadcast_task
      reply = c.get("/health")
      assert reply.status_code == 200
      data = reply.json()
      assert data["version"] == dashboard.APP_VERSION
      assert data["broadcaster"]["task_running"]
      assert data["mqtt"]["network_loop_alive"]
      assert "host" not in data["mqtt"]
      mqtt._thread.is_alive = lambda: False
      assert c.get("/health").status_code == 503
      mqtt._thread.is_alive = lambda: True
    assert task.done() and not task.cancelled() and task.exception() is None


def test_disconnected_health_not_misreported_as_ready(client):
  assert client.get("/health").status_code == 503


def test_refused_connack_does_not_register_subscriptions(client):
  subscriptions = []
  mqtt = SimpleNamespace(subscribe=lambda *a, **kw: subscriptions.append(a))
  dashboard.mqtt_on_connect(mqtt, None, None, SimpleNamespace(is_failure=True))
  assert not dashboard.broker_state["connected"]
  assert not subscriptions


def test_callback_survives_an_error(client, monkeypatch, capsys):
  secret = "unprintable-test-value"
  msg = SimpleNamespace(topic="meshcore/test/observer/status", payload=b"{}", retain=False)
  before = client.get("/health").json()["mqtt"]["callback_errors_total"]
  with monkeypatch.context() as patch:
    def fail(_):
      raise ValueError(secret)
    patch.setattr(dashboard, "_decode_payload", fail)
    dashboard.mqtt_on_message(None, None, msg)
  dashboard.mqtt_on_message(None, None, msg)
  assert dashboard.message_total == 1
  assert client.get("/health").json()["mqtt"]["callback_errors_total"] == before + 1
  assert secret not in capsys.readouterr().out


def test_real_lifespan_workers_commit_and_drain(tmp_path, monkeypatch):
  import sqlite3
  from contextlib import closing
  db = tmp_path / "lifecycle.db"
  monkeypatch.setattr(dashboard, "PACKET_DB_PATH", str(db))
  monkeypatch.setattr(dashboard, "BATTERYINFO_ENABLED", True)
  monkeypatch.setattr(dashboard, "BATTERYINFO_CHANNEL_KEY", "12" * 16)
  monkeypatch.setattr(dashboard, "start_mqtt", lambda: None)
  monkeypatch.setattr(dashboard, "stop_mqtt", lambda: None)
  with TestClient(dashboard.app) as client:
    data = client.get("/health").json()
    assert data["writer"]["healthy"] and data["writer"]["running"]
    assert data["decoder"]["healthy"]
    decoder = dashboard._decoder.child
    for i in range(32):
      dashboard.mqtt_on_message(None, None, SimpleNamespace(
        topic="meshcore/test/node/packets", retain=False,
        payload=('{"packet_type":"2","hash":"n%d"}' % i).encode()))
  assert dashboard.packet_db is dashboard._decoder is dashboard._writer is None
  assert decoder.poll() is not None
  with closing(sqlite3.connect(db)) as conn:
    assert conn.execute("SELECT COUNT(*) FROM packets").fetchone()[0] == 32
    assert conn.execute("SELECT COUNT(*) FROM traffic_events").fetchone()[0] == 32
