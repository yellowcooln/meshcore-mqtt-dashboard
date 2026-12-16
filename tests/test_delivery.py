import asyncio
from contextlib import ExitStack
import json
from types import SimpleNamespace

import pytest

import app as dashboard


def send(i):
  msg = SimpleNamespace(topic="meshcore/TEST/node/packets", retain=False, payload=json.dumps({
    "origin_id": "test-node", "route": "F", "packet_type": "2", "hash": f"{i:016X}",
  }).encode())
  dashboard.mqtt_on_message(None, None, msg)


@pytest.mark.parametrize("page, fields", [
  ("dashboard", {"nodes", "sys_topics", "stats"}),
  ("traffic", {"traffic"}), ("neighbors", {"neighbors"}), ("battery", set()),
])
def test_page_baseline_is_scoped(client, page, fields, monkeypatch):
  monkeypatch.setattr(dashboard, "BATTERYINFO_ENABLED", True)
  with client.websocket_connect(f"/ws?page={page}&stream=2") as ws:
    data = ws.receive_json()
    assert set(data) == fields | {"type", "revision", "broker"}
    assert data["revision"] == 0


def test_v2_streams_deliver_exact_traffic_and_keep_legacy(client):
  with ExitStack() as stack:
    pages = ("dashboard", "traffic", "neighbors", "legacy")
    sockets = {page: stack.enter_context(client.websocket_connect(
      "/ws" if page == "legacy" else f"/ws?page={page}&stream=2")) for page in pages}
    for page, ws in sockets.items():
      msg = ws.receive_json()
      assert msg["type"] == "snapshot"
      if page == "legacy":
        assert "revision" not in msg and "traffic" in msg and "neighbors" in msg
      else:
        assert msg["revision"] == 0
    for i in range(60):
      send(i)
    dashboard._queue_broadcast({"type": "broker_status", "broker": {"connected": True}})
    for page, ws in sockets.items():
      received = []
      for i in range(150):
        msg = ws.receive_json()
        if page != "legacy":
          assert (msg["base"], msg["revision"]) == (i, i + 1)
        if msg["type"] == "broker_status":
          break
        if msg["type"] not in {"heartbeat", "stats_update"}:
          received.append(msg)
      else:
        pytest.fail("missing end marker")
      kinds = [item["type"] for item in received]
      if page == "neighbors":
        assert received == []
      elif page == "dashboard":
        assert set(kinds) == {"node_update"}
        assert received[-1]["node"]["message_count"] == 60
      elif page == "traffic":
        assert set(kinds) == {"traffic_update"}
        assert sum(len(m["events"]) if "events" in m else 1 for m in received) == 60
        assert received[-1]["traffic"]["unique_packets_total"] == 60
      else:
        assert kinds.count("traffic_update") == kinds.count("node_update") == 60
        assert all("revision" not in m for m in received)


def test_traffic_view_is_not_computed_for_dashboard_only(client, monkeypatch):
  calls = []
  monkeypatch.setattr(dashboard, "_build_traffic", lambda *a, **kw: calls.append(True))
  with client.websocket_connect("/ws?page=dashboard&stream=2") as ws:
    ws.receive_json()
    send(1)
    assert ws.receive_json()["type"] == "node_update"
    assert not calls


def test_slow_viewer_cannot_hold_up_peers():
  from live_stream import Delivery
  async def scenario():
    stream = Delivery(timeout=0.05, interval=0.001)
    slow, fast = stream.subscribe("dashboard"), stream.subscribe("dashboard")
    blocked = asyncio.Event()
    class Socket:
      async def send_text(self, raw):
        await blocked.wait()
    got = []
    class Healthy:
      async def send_text(self, raw):
        got.append(json.loads(raw))
    stream.publish({"type": "broker_status", "broker": {"connected": True}})
    stream.distribute(stream.collect(lambda: {}))
    reader = asyncio.create_task(stream.sender(Socket(), slow))
    writer = asyncio.create_task(stream.sender(Healthy(), fast))
    try:
      with pytest.raises(TimeoutError):
        await asyncio.wait_for(asyncio.shield(reader), timeout=1)
      assert reader.done() and got[0]["revision"] == 1
    finally:
      blocked.set()
      writer.cancel()
      await asyncio.gather(reader, writer, return_exceptions=True)
  asyncio.run(scenario())


def test_overloaded_subscriber_resynchronizes_without_losing_history(client):
  from live_stream import Viewer
  slow = Viewer("traffic")
  dashboard.delivery.activate(slow)
  try:
    with dashboard.ingest_gate:
      for i in range(1040):
        send(i)
      dashboard.delivery.distribute(dashboard._collect_updates(False, False))
    assert slow.closed
    assert dashboard.delivery.health()["overflows_total"] == 1
    with client.websocket_connect("/ws?page=traffic&stream=2") as ws:
      snapshot = ws.receive_json()
      assert snapshot["revision"] == 0
      assert snapshot["traffic"]["unique_packets_total"] == 1040
      send(1040)
      update = ws.receive_json()
      assert update["base"] == 0 and len(update["events"]) == 1
      assert update["traffic"]["unique_packets_total"] == 1041
  finally:
    dashboard.delivery.remove(slow)


def test_battery_disabled_rejects_new_stream(client):
  from starlette.websockets import WebSocketDisconnect
  with pytest.raises(WebSocketDisconnect):
    with client.websocket_connect("/ws?page=battery&stream=2"):
      pytest.fail("disabled stream accepted")


def test_unrelated_updates_do_not_trigger_battery_refresh(client, monkeypatch):
  monkeypatch.setattr(dashboard, "BATTERYINFO_ENABLED", True)
  with client.websocket_connect("/ws?page=battery&stream=2") as ws:
    assert ws.receive_json()["type"] == "snapshot"
    send(4)
    dashboard._queue_broadcast({"type": "battery_update"})
    assert ws.receive_json() == {"type": "battery_update", "base": 0, "revision": 1}


def test_backpressure_bounds_pending_frames_not_just_batches():
  from live_stream import Delivery
  stream = Delivery()
  peer = stream.subscribe("dashboard")
  for _ in range(3):
    for i in range(512):
      stream.publish({"type": "node_update", "node": {"node_id": str(i)}})
    stream.distribute(stream.collect(lambda: {}))
  assert peer.closed
  assert stream.health()["connected_clients"] == 0


def test_neighbors_only_send_changed_observers_and_removals(client):
  observer, peer = "11" * 32, "22" * 32
  msg = SimpleNamespace(topic=f"meshcore/TEST/{observer}/neighbors", retain=False,
                        payload=json.dumps({"origin_id": observer, "origin": "Observer",
                          "neighbors": [{"pubkey": peer, "snr": 8.5, "heard_secs_ago": 5,
                                         "status": "responded"}]}).encode())
  with client.websocket_connect("/ws?page=neighbors&stream=2") as ws:
    assert ws.receive_json()["neighbors"]["links"] == []
    dashboard.mqtt_on_message(None, None, msg)
    first = ws.receive_json()
    assert first["type"] == "neighbors_delta"
    assert first["upsert"][0]["neighbors"][0]["pubkey"] == peer
    assert first["removed"] == []
    msg.payload = b""
    dashboard.mqtt_on_message(None, None, msg)
    removed = ws.receive_json()
    assert removed["base"] == first["revision"]
    assert removed["upsert"] == [] and removed["removed"] == [observer]
    assert not dashboard._build_neighbors_topology()["observers"]


def test_disconnect_while_building_snapshot_cannot_be_lost(client, monkeypatch):
  import threading
  from concurrent.futures import ThreadPoolExecutor
  from live_stream import Viewer
  monkeypatch.setitem(dashboard.broker_state, "connected", True)
  captured, release = threading.Event(), threading.Event()
  original = dashboard._build_neighbors_topology
  def paused():
    captured.set()
    assert release.wait(3)
    return original()
  monkeypatch.setattr(dashboard, "_build_neighbors_topology", paused)
  viewer = Viewer("neighbors")
  try:
    # Capture the snapshot before attempting the disconnect from a second thread.
    with ThreadPoolExecutor(max_workers=2) as threads:
      building = threads.submit(dashboard._subscribe, viewer, "neighbors")
      assert captured.wait(1)
      disconnect = threads.submit(dashboard.mqtt_on_disconnect, None, None)
      try:
        disconnect.result(timeout=0.15)
      except TimeoutError:
        pass
      finally:
        release.set()
      snapshot = building.result(timeout=2)
      disconnect.result(timeout=2)
    assert snapshot["broker"]["connected"]
    assert not dashboard.broker_state["connected"]
    assert any(m["type"] == "broker_status" and not m["broker"]["connected"] for m in viewer.pending) or viewer.queued
  finally:
    release.set()
    dashboard.delivery.remove(viewer)
