"""Offline traffic replay using the actual callback, HTTP server, sockets and SQLite.

Run from the repository: python tools/benchmark.py --packets 1000
No broker is contacted. Timings include local callback and WebSocket work, not RF.
"""
import argparse
import asyncio
from contextlib import AsyncExitStack, closing
import json
import os
from pathlib import Path
import socket
import sqlite3
import sys
import tempfile
from time import perf_counter
from types import SimpleNamespace
import urllib.request

import uvicorn
from websockets.asyncio.client import connect


async def run(count, db):
  # Force a scratch database even if the caller has operator settings exported.
  os.environ.update(PACKET_DB_PATH=str(db), ROLE_OVERRIDES_FILE="", MQTT_HOST="127.0.0.1",
                    BATTERYINFO_ENABLED="false", PACKET_RETENTION_SECONDS="7200",
                    DASH_API_TOKEN="", SYS_TOPICS_ENABLED="false")
  sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
  import app
  app.start_mqtt = lambda: None
  with socket.socket() as listener:
    listener.bind(("127.0.0.1", 0))
    host = f"127.0.0.1:{listener.getsockname()[1]}"
    server = uvicorn.Server(uvicorn.Config(app.app, log_level="error", lifespan="on"))
    task = asyncio.create_task(server.serve(sockets=[listener]))
    events = {"dashboard": 0, "traffic": 0, "neighbors": 0}
    sizes = dict.fromkeys(events, 0)
    unexpected = 0
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def produce():
      for i in range(count):
        key = f"{i % 100 + 1:064x}"
        payload = {"packet_type": "2", "origin_id": key, "route": "F", "hash": f"{i:016x}"}
        app.mqtt_on_message(None, None, SimpleNamespace(topic=f"meshcore/TEST/{key}/packets",
                            retain=False, payload=json.dumps(payload).encode()))
      app._queue_broadcast({"type": "broker_status", "broker": {"connected": False}})

    async def consume(page, ws):
      nonlocal unexpected
      revision = 0
      async for raw in ws:
        frame = json.loads(raw)
        assert frame["base"] == revision and frame["revision"] == revision + 1
        revision += 1
        kind = frame["type"]
        if kind == "broker_status":
          return
        if kind in {"heartbeat", "stats_update"}:
          continue
        sizes[page] += len(raw.encode())
        if page == "traffic" and kind == "traffic_update":
          events[page] += len(frame["events"]) if "events" in frame else 1
        elif page == "dashboard" and kind == "node_update":
          events[page] += 1
        else:
          unexpected += 1
      raise AssertionError("stream closed before end marker")

    def read_stats():
      start = perf_counter()
      with opener.open(f"http://{host}/stats", timeout=5) as response:
        assert "messages_total" in json.load(response)
      return round((perf_counter() - start) * 1000, 2)

    try:
      while not server.started:
        if task.done():
          await task
          raise RuntimeError("server failed to start")
        await asyncio.sleep(0.01)
      async with AsyncExitStack() as stack:
        clients = {}
        for page in events:
          ws = await stack.enter_async_context(connect(f"ws://{host}/ws?page={page}&stream=2",
                                                       proxy=None, max_size=8 * 1024 * 1024))
          assert json.loads(await ws.recv())["revision"] == 0
          clients[page] = ws
        start = perf_counter()
        results = await asyncio.gather(asyncio.to_thread(read_stats), asyncio.to_thread(produce),
                                       *(consume(p, ws) for p, ws in clients.items()))
        elapsed = round((perf_counter() - start) * 1000, 2)
        assert events == {"dashboard": count, "neighbors": 0, "traffic": count}
        assert not unexpected and not app.callback_errors
    finally:
      server.should_exit = True
      await task
  with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True)) as conn:
    persisted = {t: conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                 for t in ("packets", "traffic_events")}
    assert all(n == count for n in persisted.values())
    check = conn.execute("PRAGMA quick_check(1)").fetchone()[0]
    assert check == "ok"
  print(json.dumps({"events": events, "json_bytes": sizes, "unexpected": unexpected,
                    "delivery_ms": elapsed, "stats_ms": results[0],
                    "persisted": persisted, "journal_checks": check}))


if __name__ == "__main__":
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("--packets", type=int, default=1000)
  args = parser.parse_args()
  if not 1 <= args.packets <= 100000:
    parser.error("choose between 1 and 100000 packets")
  with tempfile.TemporaryDirectory() as work:
    asyncio.run(asyncio.wait_for(run(args.packets, Path(work) / "fixture.db"), timeout=90))
