"""Per-viewer flow control. No socket I/O on the MQTT thread or shared dispatcher."""
import asyncio
from dataclasses import dataclass, field
from itertools import groupby
import json
import threading


PAGES = {
  "dashboard": {"node_update", "node_remove", "stats_update", "sys_update"},
  "neighbors": {"neighbors_delta"},
  "traffic": {"traffic_update"},
  "battery": {"battery_update"},
}
LEGACY = {"node_update", "node_remove", "sys_update", "neighbors_update", "traffic_update"}


@dataclass(eq=False)
class Viewer:
  page: str | None
  pending: list = field(default_factory=list)
  queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=64))
  queued: int = 0
  overflow: bool = False
  closed: bool = False
  revision: int = 0

  def accepts(self, kind):
    if kind == "broker_status":
      return True
    if self.page is None:
      return kind in LEGACY
    return kind == "heartbeat" or kind in PAGES[self.page]


class Delivery:
  def __init__(self, timeout=5.0, interval=0.05):
    self.lock = threading.Lock()
    self.viewers = set()
    self.timeout = timeout
    self.interval = interval
    self.send_failures = 0
    self.overflows = 0

  def subscribe(self, page):
    viewer = Viewer(page)
    self.activate(viewer)
    return viewer

  def activate(self, viewer):
    with self.lock:
      if not viewer.closed:
        self.viewers.add(viewer)

  def remove(self, viewer):
    with self.lock:
      viewer.closed = True
      self.viewers.discard(viewer)
      viewer.pending.clear()

  def interested(self, kind=None, *, legacy=False):
    with self.lock:
      return any((not legacy or v.page is None) and (kind is None or v.accepts(kind))
                 for v in self.viewers)

  def health(self):
    with self.lock:
      return {"connected_clients": len(self.viewers),
              "queue_depth": sum(len(v.pending) + v.queued for v in self.viewers),
              "send_failures_total": self.send_failures, "overflows_total": self.overflows}

  def publish(self, message):
    # One immutable message shared by interested clients. A stalled browser must
    # reconnect to an authoritative snapshot, never silently miss a delta.
    with self.lock:
      for v in self.viewers:
        if not v.overflow and v.accepts(message["type"]):
          if len(v.pending) >= 1024:
            v.overflow = True
          else:
            v.pending.append(message)

  def collect(self, traffic):
    """Take one consistent batch under the same ingest gate as subscriptions."""
    batches = []
    with self.lock:
      for v in self.viewers:
        if v.pending or v.overflow:
          batches.append((v, v.pending))
          v.pending = []
    summary = None
    result = []
    for v, messages in batches:
      out = []
      if not v.overflow:
        for kind, group in groupby(messages, lambda m: m["type"]):
          if v.page and kind == "traffic_update":
            if summary is None:
              summary = traffic()
            events = [item["event"] for item in group]
            out.append({"type": kind, "events": events, "traffic": summary})
          elif v.page and kind == "neighbors_delta":
            # Last mutation per observer wins; other observers are independent.
            changed, names = {}, {}
            for item in group:
              names.update(item["names"])
              for row in item["upsert"]:
                changed[row["observer_id"]] = row
              for key in item["removed"]:
                changed[key] = None
            out.append({"type": kind, "names": names,
                        "upsert": [row for row in changed.values() if row],
                        "removed": [key for key, row in changed.items() if not row]})
          elif v.page and kind in ("battery_update", "stats_update"):
            out.append(list(group)[-1])
          else:
            out.extend(group)
      result.append((v, out))
    return result

  def distribute(self, batches):
    # Only the event loop handles asyncio.Queue objects. Store batches by
    # reference, capping lag by both batch count and queued frame count.
    for v, rows in batches:
      if v.closed:
        continue
      count = sum(len(row.get("events", ())) or 1 for row in rows)
      if v.overflow or v.queue.full() or v.queued + count > 1024:
        self.overflows += 1
        self.remove(v)
        while not v.queue.empty():
          v.queue.get_nowait()
        v.queue.put_nowait(None)
      elif rows:
        v.queued += count
        v.queue.put_nowait((rows, count))

  async def sender(self, ws, viewer):
    while True:
      batch = await viewer.queue.get()
      if batch is None:
        return
      batch, count = batch
      viewer.queued -= count
      try:
        async with asyncio.timeout(self.timeout):
          for message in batch:
            if viewer.closed:
              return
            if viewer.page:
              message = {**message, "base": viewer.revision, "revision": viewer.revision + 1}
              viewer.revision += 1
            await ws.send_text(json.dumps(message, separators=(",", ":")))
      except (TimeoutError, OSError, RuntimeError):
        self.send_failures += 1
        raise
