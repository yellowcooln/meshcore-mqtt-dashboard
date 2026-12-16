"""Idle windows must expire even if MQTT does not deliver another packet."""
from types import SimpleNamespace
from unittest.mock import patch

import app as dashboard


def receive(name):
  dashboard.mqtt_on_message(None, None, SimpleNamespace(
    topic=f"meshcore/TEST/{name}/status", retain=False,
    payload=('{"origin_id":"' + name + '"}').encode(),
  ))


def test_rolling_rate_expires_without_another_packet(client, monkeypatch):
  monkeypatch.setattr(dashboard, "STATS_WINDOW_SECONDS", 60)
  with patch.object(dashboard, "time", SimpleNamespace(time=lambda: 1000.0)):
    receive("A")
  assert dashboard._build_stats(1060.0)["messages_per_min"] == 1
  idle = dashboard._build_stats(1060.01)
  assert idle["messages_per_min"] == 0
  assert idle["messages_total"] == 1


def test_idle_expiry_respects_a_refreshed_node(client, monkeypatch):
  monkeypatch.setattr(dashboard, "MQTT_ONLINE_SECONDS", 10)
  monkeypatch.setattr(dashboard, "NODE_PURGE_SECONDS", 20)
  with patch.object(dashboard, "time", SimpleNamespace(time=lambda: 1000.0)):
    receive("A")
    receive("B")
  with patch.object(dashboard, "time", SimpleNamespace(time=lambda: 1009.0)):
    receive("A")
  assert dashboard._build_stats(1011.0)["nodes_online"] == 1
  idle = dashboard._build_stats(1021.0)
  assert (idle["nodes_total"], idle["nodes_online"]) == (1, 0)
  assert set(dashboard.nodes) == {"A"}
  assert dashboard._build_stats(1030.0)["nodes_total"] == 0
