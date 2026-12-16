"""Retained public topology observations. Never persist packet or uploader metadata here."""
import asyncio
from contextlib import asynccontextmanager
import json
import logging
import math
import re
import os
import sqlite3
import time


def retention(value):
  try:
    return max(0, min(int(value), 30 * 86400))
  except (TypeError, ValueError):
    return 604800


NEIGHBOR_HISTORY_SECONDS = retention(os.getenv("NEIGHBOR_HISTORY_SECONDS"))
MAX_EVENTS = 512
MAX_ROWS = 250_000
PURGE_BATCH = 512


def initialize(db):
  first = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='neighbor_history'").fetchone() is None
  db.execute("""
    CREATE TABLE IF NOT EXISTS neighbor_history (
      id INTEGER PRIMARY KEY,
      at REAL NOT NULL,
      observer BLOB NOT NULL,
      neighbor BLOB,
      kind TEXT NOT NULL,
      neighbor_count INTEGER,
      snr REAL,
      heard_at REAL,
      scopes TEXT
    )
  """)
  db.execute("CREATE INDEX IF NOT EXISTS neighbor_history_time ON neighbor_history(at, id)")
  db.execute("CREATE INDEX IF NOT EXISTS neighbor_history_rx ON neighbor_history(observer, at, id)")
  db.execute("CREATE INDEX IF NOT EXISTS neighbor_history_tx ON neighbor_history(neighbor, at, id)")
  db.execute("CREATE INDEX IF NOT EXISTS neighbor_history_link ON neighbor_history(observer, neighbor, at, id)")
  if first and NEIGHBOR_HISTORY_SECONDS:
    # Existing installations only have the most recent report per observer.
    # Do not seed again at restart, including after expiry or a tombstone.
    for observer, payload in db.execute("SELECT observer_id, payload_json FROM neighbor_snapshots"):
      try:
        snapshot = json.loads(payload)
        if (not isinstance(snapshot, dict) or snapshot.get("observer_id") != observer
            or not re.fullmatch(r"[0-9a-f]{64}", observer) or not math.isfinite(snapshot["reported_at"])
            or not isinstance(snapshot.get("neighbors"), list)
            or any(not re.fullmatch(r"[0-9a-f]{64}", n["pubkey"]) for n in snapshot["neighbors"])):
          continue
        rows = observations(None, snapshot)
      except (ValueError, KeyError, TypeError, RecursionError, OverflowError):
        continue
      append(db, rows)


def _scope_change(previous, current):
  if not previous or not current:
    return None
  before, after = previous.get("scopes", []), current.get("scopes", [])
  if set(before) == set(after):
    return None
  # JSON input can contain escaped lone surrogates, not encodable in JSONResponse.
  clean = {name: [scope.encode("utf-8", "replace").decode("utf-8") for scope in scopes]
           for name, scopes in (("before", before), ("after", after))}
  return json.dumps(clean, ensure_ascii=False, separators=(",", ":"))


def _measurements(snapshot):
  # Compare the uploader fields only. Without a valid source clock, the
  # normalizer computes different absolute RF timestamps on every delivery.
  return {n["pubkey"]: (n["snr"], n["heard_secs_ago"], n["scopes"], n["status"])
          for n in snapshot["neighbors"]}


def observations(previous, current, *, retained=False):
  """Project a complete accepted replacement before taking the shared DB lock.

  A missing current report means MQTT deletion, not a zero-neighbor report.
  The first observation is a baseline, not evidence of a newly formed link.
  """
  if not NEIGHBOR_HISTORY_SECONDS or not (previous or current):
    return []
  now = time.time()
  at = current["reported_at"] if current else now
  if at < now - NEIGHBOR_HISTORY_SECONDS:
    return []
  if previous and current:
    same_source = previous.get("reported_at") == at or (
      retained and previous.get("source_timestamp") == current.get("source_timestamp")
    )
    if same_source and previous.get("scopes") == current.get("scopes") and _measurements(previous) == _measurements(current):
      return []
  observer = bytes.fromhex((current or previous)["observer_id"])
  old = {n["pubkey"]: n for n in previous["neighbors"]} if previous else {}
  new = {n["pubkey"]: n for n in current["neighbors"]} if current else {}
  rows = [(at, observer, None, "report" if current else "removed",
           len(new) if current else None, None, None, _scope_change(previous, current))]
  for key, link in new.items():
    kind = "sample" if key in old else "added" if previous else "baseline"
    rows.append((at, observer, bytes.fromhex(key), kind, None, link["snr"],
                 link["heard_at"], _scope_change(old.get(key), link)))
  for key in old.keys() - new.keys():
    rows.append((at, observer, bytes.fromhex(key), "dropped", None, None, None, None))
  return rows


def append(db, rows):
  """Caller owns the same transaction as the latest snapshot change."""
  if rows:
    db.executemany("""
      INSERT INTO neighbor_history(at, observer, neighbor, kind, neighbor_count, snr, heard_at, scopes)
      VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, rows)
    # Bound even bursts without counting or walking the retained table. Holes
    # from out-of-order expiry can make this conservative, never larger.
    db.execute("DELETE FROM neighbor_history WHERE id <= last_insert_rowid() - ?", (MAX_ROWS,))


def _expire(db, lock):
  cutoff = time.time() - NEIGHBOR_HISTORY_SECONDS if NEIGHBOR_HISTORY_SECONDS else float("inf")
  with lock, db:
    return db.execute("""
      DELETE FROM neighbor_history WHERE id IN (
        SELECT id FROM neighbor_history WHERE at < ? ORDER BY at LIMIT ?
      )
    """, (cutoff, PURGE_BATCH)).rowcount


@asynccontextmanager
async def maintenance(db, lock, interval=30):
  """Expire even with idle MQTT and no viewers. Drain before SQLite closes."""
  stop = asyncio.Event()

  async def worker():
    while not stop.is_set():
      try:
        deleted = await asyncio.to_thread(_expire, db, lock)
        if deleted == PURGE_BATCH:
          continue  # The next batch reacquires the lock on a fresh worker turn.
        if not NEIGHBOR_HISTORY_SECONDS:
          return
      except sqlite3.Error:
        logging.getLogger(__name__).warning("Neighbor history expiry failed; will retry")
      try:
        await asyncio.wait_for(stop.wait(), timeout=interval)
      except TimeoutError:
        pass

  task = asyncio.create_task(worker())
  try:
    yield
  finally:
    stop.set()
    await task


def _queries(node, peer):
  # Two bounded index walks instead of sorting all rows matching an OR.
  if not node:
    return [("", ())]
  key = bytes.fromhex(node)
  if not peer:
    return [("observer = ? AND ", (key,)), ("neighbor = ? AND ", (key,))]
  return [("observer = ? AND neighbor IS NULL AND ", (key,)),
          ("observer = ? AND neighbor = ? AND ", (key, bytes.fromhex(peer)))]


def history(db, lock, node, peer, limit):
  now = time.time()
  cutoff = now - NEIGHBOR_HISTORY_SECONDS
  enabled = bool(NEIGHBOR_HISTORY_SECONDS and db is not None)
  rows = []
  if enabled:
    with lock:
      for predicate, args in _queries(node, peer):
        rows.extend(db.execute(f"""
          SELECT at, id, observer, neighbor, kind, neighbor_count, snr, heard_at, scopes
          FROM neighbor_history WHERE {predicate}at >= ? ORDER BY at DESC, id DESC LIMIT ?
        """, (*args, cutoff, limit + 1)).fetchall())
    rows.sort(reverse=True)
  events = [
    {"at": at, "observer_id": observer.hex(), "neighbor_id": peer.hex() if peer else None,
     "kind": kind, "neighbor_count": count, "snr": snr, "heard_at": heard,
     "scopes": json.loads(scopes) if scopes else None}
    for at, _, observer, peer, kind, count, snr, heard, scopes in reversed(rows[:limit])
  ]
  return {"enabled": enabled, "retention_seconds": NEIGHBOR_HISTORY_SECONDS,
          "as_of": now, "cutoff": cutoff, "limit": limit, "storage_limit": MAX_ROWS,
          "first_at": events[0]["at"] if events else None,
          "last_at": events[-1]["at"] if events else None,
          "truncated": len(rows) > limit, "events": events}
