"""Ordered packet and traffic transactions for the dashboard's shared SQLite connection."""

import logging
import threading
import time
from collections import deque
from itertools import islice


PACKET = """INSERT INTO packets (ts, topic, node_id, name, role, payload_text, payload_json)
            VALUES (?, ?, ?, ?, ?, ?, ?)"""
TRAFFIC = """INSERT INTO traffic_events (ts, dedupe_key, route_class, payload_class, node_id, name, topic)
             VALUES (?, ?, ?, ?, ?, ?, ?)"""
BATCH_SIZE = 128
BATCH_SECONDS = 0.05
QUEUE_CAPACITY = 4096
PURGE_LIMIT = 512
PURGE_SECONDS = 60
PURGE_CATCHUP_SECONDS = 0.05


def sqlite_text(value):
  if isinstance(value, str):
    return value.encode("utf-8", "backslashreplace").decode("utf-8")
  return value


def _write_batch(db, rows, packet_seconds, battery_seconds, purge):
  """Caller owns the connection lock through commit or rollback. Return whether to catch up."""
  more = False
  with db:
    for statement, values in rows:
      try:
        db.execute(statement, values)
      except UnicodeEncodeError:
        # JSON allows escaped lone surrogates in metadata. SQLite cannot bind them as UTF-8.
        db.execute(statement, tuple(sqlite_text(value) for value in values))
    if purge:
      now = time.time()
      windows = {"batteryinfo_events": battery_seconds}
      if packet_seconds > 0:
        windows.update(packets=packet_seconds, traffic_events=packet_seconds)
      for table, seconds in windows.items():
        # Use the existing timestamp indexes without relying on SQLite's optional DELETE LIMIT.
        deleted = db.execute(
          f"DELETE FROM {table} WHERE id IN "
          f"(SELECT id FROM {table} WHERE ts < ? ORDER BY ts LIMIT ?)",
          (now - seconds, PURGE_LIMIT),
        ).rowcount
        if deleted == PURGE_LIMIT:
          more = True
  return more


def write_sync(db, row, packet_seconds, battery_seconds, last_purge):
  now = time.time()
  due = now - last_purge >= PURGE_SECONDS
  more = _write_batch(db, [row], packet_seconds, battery_seconds, due)
  return now if due and not more else last_purge


class PacketWriter:
  def __init__(self, db, db_lock, packet_seconds, battery_seconds):
    self.db = db
    self.db_lock = db_lock
    self.packet_seconds = packet_seconds
    self.battery_seconds = battery_seconds
    self.changed = threading.Condition()
    self.rows = deque()
    self.committed = 0
    self.flush_target = 0
    self.failures = 0
    self.last_error = None
    self.stopping = False
    self.closing = False
    self.thread = threading.Thread(target=self._run, name="packet-writer", daemon=True)
    self.thread.start()

  def release_producer(self):
    # Paho serializes callbacks. Reserve room for the in-flight packet and
    # traffic row before joining it, even if SQLite is currently unavailable.
    with self.changed:
      self.closing = True
      self.changed.notify_all()

  def submit(self, statement, values):
    with self.changed:
      # In-flight rows still count against capacity until SQLite commits.
      self.changed.wait_for(lambda: len(self.rows) < QUEUE_CAPACITY or self.stopping or self.closing)
      if self.stopping or (self.closing and len(self.rows) >= QUEUE_CAPACITY + 2):
        raise RuntimeError("Packet writer is stopping")
      self.rows.append((statement, values))
      if len(self.rows) == 1 or len(self.rows) == BATCH_SIZE:
        self.changed.notify_all()

  def health(self):
    with self.changed:
      running = self.thread.is_alive()
      return {
        "running": running,
        "healthy": running and not self.stopping and not self.last_error and len(self.rows) < QUEUE_CAPACITY,
        "queue_depth": len(self.rows),
        "queue_capacity": QUEUE_CAPACITY,
        "committed": self.committed,
        "failures": self.failures,
        "last_error": self.last_error,
      }

  def flush(self, timeout):
    # A continuous stream of new rows must not starve a waiting reader.
    with self.changed:
      target = self.committed + len(self.rows)
      self.flush_target = target
      self.changed.notify_all()
      return self.changed.wait_for(lambda: self.committed >= target, timeout)

  def stop(self, timeout):
    with self.changed:
      self.stopping = True
      self.changed.notify_all()
    self.thread.join(timeout)
    if self.thread.is_alive():
      raise TimeoutError("Packet writer is still draining; keep SQLite open")
    if self.rows:
      raise RuntimeError("Packet writer stopped with uncommitted rows")

  def _run(self):
    next_purge = 0.0
    retry_delay = 0.05
    while True:
      with self.changed:
        self.changed.wait_for(lambda: self.rows or self.stopping, next_purge - time.monotonic())
        if self.stopping and not self.rows:
          return
        if self.rows:
          self.changed.wait_for(
            lambda: len(self.rows) >= BATCH_SIZE or self.stopping or self.last_error
            or self.flush_target > self.committed,
            BATCH_SECONDS,
          )
        batch = tuple(islice(self.rows, BATCH_SIZE))

      try:
        with self.db_lock:
          due = time.monotonic() >= next_purge
          more = _write_batch(self.db, batch, self.packet_seconds, self.battery_seconds, due)
      except Exception as exc:
        # Keep the uncommitted prefix in place. Never publish SQL, row data or error text.
        with self.changed:
          first_failure = self.last_error is None
          self.last_error = type(exc).__name__
          self.failures += 1
        if first_failure:
          logging.getLogger(__name__).warning("Packet writer retrying after %s", self.last_error)
        time.sleep(retry_delay)
        retry_delay = min(1.0, retry_delay * 2)
        continue

      if due:
        next_purge = time.monotonic() + (PURGE_CATCHUP_SECONDS if more else PURGE_SECONDS)
      retry_delay = 0.05
      with self.changed:
        self.last_error = None
        for _ in batch:
          self.rows.popleft()
        self.committed += len(batch)
        self.changed.notify_all()
