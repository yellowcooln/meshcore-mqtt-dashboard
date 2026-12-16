import json
from pathlib import Path
import subprocess

import app as dashboard_app


def check_stream(client, page, route, snapshot, **extra):
  response = client.get(route)
  assert response.status_code == 200
  shared_url = f"/static/live-ui.js?v={dashboard_app.APP_VERSION}"
  assert f'<script src="{shared_url}"></script>' in response.text
  shared = client.get(shared_url)
  assert shared.status_code == 200
  fixture = {"page": page, "html": response.text, "shared": shared.text, "snapshot": snapshot, **extra}
  harness = Path(__file__).with_name("live_ui_harness.cjs")
  result = subprocess.run(["node", str(harness), "stream"], input=json.dumps(fixture),
                          text=True, capture_output=True, timeout=10)
  assert result.returncode == 0, result.stdout + result.stderr


def test_dashboard_stream(client):
  check_stream(client, "dashboard", "/", {"nodes": [], "stats": dashboard_app._build_stats(0), "sys_topics": {}})


def test_traffic_stream(client):
  check_stream(client, "traffic", "/traffic", {"traffic": dashboard_app._build_traffic(1710000301.125)})


def test_neighbors_stream(client):
  first, second, peer = (prefix * 32 for prefix in ("a1", "b2", "c3"))

  def observer(key, name, neighbors):
    return dashboard_app._normalize_neighbors_snapshot(f"meshcore/USA/{key}/neighbors", {
      "origin": name, "origin_id": key, "self": {"scopes": "North, East"},
      "neighbors": [{"pubkey": other, "snr": 4.5, "heard_secs_ago": 123,
                     "status": "responded"} for other in neighbors],
    }, 1710000301.125)

  dashboard_app.neighbor_snapshots[first] = observer(first, "A", [peer])
  snapshot = dashboard_app._build_neighbors_topology()
  upsert = [observer(first, "A2", []), observer(second, "B", [first, peer])]
  dashboard_app.neighbor_snapshots.update({item["observer_id"]: item for item in upsert})
  expected = dashboard_app._build_neighbors_topology()
  check_stream(client, "neighbors", "/neighbors", {"neighbors": snapshot}, upsert=upsert, expected=expected)


def test_battery_stream(client, monkeypatch):
  monkeypatch.setattr(dashboard_app, "BATTERYINFO_ENABLED", True)
  monkeypatch.setattr(dashboard_app, "DASH_API_TOKEN", "fixture")
  disabled = client.get("/batteryinfo/data").json()
  assert disabled["enabled"] is False
  check_stream(client, "battery", "/batteryinfo", {}, disabled=disabled)
