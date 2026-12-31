"""Dashboard traffic views over a compact, rebuildable observation index.

Only this module reads the index. MQTT, the live chart protocol and the packet
writer never wait for an analytics request or process a backlog of old JSON.
"""
from collections import Counter, defaultdict
from contextlib import closing
from functools import lru_cache
import hashlib
import json
import logging
import math
from pathlib import Path
import re
import sqlite3
import threading
import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import HTTPException


WINDOWS = (300, 900, 3600, 21600, 43200, 86400)
ROUTES = ("flood", "direct", "other")
PAYLOADS = ("trace", "advert", "message", "other")
TYPES = {
  0: "Request", 1: "Response", 2: "Direct message", 3: "Acknowledgement",
  4: "Advert", 5: "Channel message", 6: "Group data", 7: "Anonymous request",
  8: "Path", 9: "Trace", 10: "Multipart", 11: "Control", 15: "Raw custom",
}
BATCH = 512


def _payload(kind):
  if kind == 4:
    return "advert"
  if kind in (8, 9):
    return "trace"
  if kind in (2, 5):
    return "message"
  return "other"


@lru_cache(maxsize=1024)
def _verified_advert(body):
  # MeshCore signs key + timestamp + app data. The reporting observer and
  # short path hashes never prove who originated a packet.
  if len(body) < 101 or body[:32] in (bytes(32), bytes([1]) + bytes(31)):
    return None
  try:
    Ed25519PublicKey.from_public_bytes(body[:32]).verify(body[36:100], body[:36] + body[100:])
  except (InvalidSignature, ValueError):
    return None
  return body[:32].hex()


def _inspect_frame(kind, raw):
  # Structural checks only. Never authenticate senders or decrypt channel data here.
  if not raw:
    return None, None, "unavailable"
  if len(raw) > 1024:
    return None, None, "unsupported"
  if not re.fullmatch(r"(?:[a-f0-9]{2}){3,512}", raw):
    return None, None, "malformed"
  data = bytes.fromhex(raw)
  if data[0] >> 6 or kind not in TYPES:
    return None, None, "unsupported"
  if data[0] >> 2 != kind:
    return None, None, "type_mismatch"
  offset = 5 if data[0] & 3 in (0, 3) else 1
  if offset >= len(data):
    return None, None, "malformed"
  width, hops = (data[offset] >> 6) + 1, data[offset] & 63
  if width == 4:
    return None, None, "malformed"
  if width * hops > 64:
    return None, None, "oversized_path"
  body = data[offset + 1 + width * hops:]
  if not body:
    return None, None, "malformed"
  status = "other"
  if kind in (5, 6, 8):
    prefix = 4 if kind == 8 else 3
    if len(body) <= prefix or (len(body) - prefix) % 16:
      status = "malformed"
    elif kind in (6, 8):
      status = "group_data" if kind == 6 else "path"
  elif kind == 10:
    if len(body) < 3:
      status = "malformed"
    elif body[0] & 15 == 3:
      status = f"ack:{body[0] >> 4}" if len(body) == 5 else "malformed"
    else:
      status = "multipart_other"
  return body, hops, status


def _frame_body(kind, raw):
  return _inspect_frame(kind, raw)[:2]


def _frame(kind, raw):
  return _identity(kind, *_frame_body(kind, raw))


def _identity(kind, body, hops):
  if body is None:
    return None, None
  # Hash the immutable payload, not the receiver-specific route. Traces also
  # include the path length as a little-endian uint16 in their identity.
  header = bytes([kind]) + (hops.to_bytes(2, "little") if kind == 9 else b"")
  return hashlib.sha256(header + body).hexdigest()[:16], _verified_advert(body) if kind == 4 else None


def signed_advert_role(payload):
  """The role belongs to the signer, never implicitly to an MQTT receiver."""
  if not isinstance(payload, dict) or str(payload.get("packet_type")).strip() not in ("4", "04"):
    return None
  raw = payload.get("raw")
  if not isinstance(raw, str) or len(raw) > 1024:
    return None
  body, _ = _frame_body(4, raw.strip().lower())
  if not body:
    return None
  digest = payload.get("hash")
  if digest not in (None, "") and str(digest).strip().lower() != hashlib.sha256(b"\x04" + body).hexdigest()[:16]:
    return None
  key = _verified_advert(body)
  if not key:
    return None
  # MeshCore AdvertData: pubkey[32], little-endian timestamp, signature[64],
  # then app flags (low nibble = device type) and optional location/features.
  flags = body[100]
  minimum = 101 + (8 if flags & 0x10 else 0) + (flags & 0x60).bit_count() * 2
  if len(body) < minimum:
    return None
  return key, int.from_bytes(body[32:36], "little"), flags & 15


def _project(row, redact):
  number, ts, topic, node, name, text = row
  node = node if isinstance(node, str) else None
  name = name if isinstance(name, str) else None
  if (not isinstance(topic, str) or not topic.endswith("/packets") or
      not isinstance(text, str) or not text):
    return None
  try:
    p = json.loads(text)
  except (ValueError, RecursionError):
    return None
  if not isinstance(p, dict) or not any(p.get(k) is not None for k in ("packet_type", "route", "hash", "raw")):
    return None
  kind = str(p.get("packet_type", "")).strip()
  kind = int(kind) if re.fullmatch(r"[0-9]{1,2}", kind) else -1
  route = {"F": "flood", "D": "direct"}.get(str(p.get("route")).strip().upper(), "other")
  direction = str(p.get("direction")).lower()
  if direction not in ("rx", "tx"):
    direction = "unknown"
  # The uploader, NOT the RF origin, owns the MQTT topic.
  parts = topic.split("/")
  observer = parts[-2] if len(parts) > 1 and parts[-2] else node
  if observer and re.fullmatch(r"[0-9a-fA-F]{64}", observer):
    observer = observer.lower()
  if node and observer and node.lower() != observer.lower():
    name = None
  observer = redact(observer[:128]) if observer else None
  name = redact(name[:128]) if name else None
  digest = str(p.get("hash") or "").strip().lower()
  digest = digest if re.fullmatch(r"[0-9a-f]{16}", digest) else None
  raw = p.get("raw")
  raw = raw.strip().lower() if isinstance(raw, str) else ""
  # Different path bytes do not make another packet with the same mesh hash.
  # With no identity, keep unrelated observations separate, never group by type.
  body, hops, status = _inspect_frame(kind, raw)
  derived, sender = _identity(kind, body, hops) if raw and (kind == 4 or not digest) else (None, None)
  identity = digest or derived or (
    hashlib.sha256(raw.encode("utf8", "replace")).digest()[:16] if raw else number)
  # A mismatched outer hash must not assign a verified identity to another packet.
  if digest and digest != derived:
    sender = None
  return (number, ts, observer, name, direction, kind, route, identity, digest, sender, status)


def recent_advert_roles(db, cutoff, limit):
  # Only during startup before MQTT starts. Bound work by the newest index
  # entries, then read one original packet per distinct signed advert. Never
  # restore packets.role: older installations persisted guesses there.
  rows = db.execute("""SELECT a.sender, p.payload_json
    FROM (SELECT sender, MAX(id) AS id FROM
      (SELECT id, sender, identity FROM traffic_observations
       WHERE ts >= ? ORDER BY ts DESC LIMIT 65536)
      WHERE sender IS NOT NULL GROUP BY sender, identity ORDER BY MAX(id) DESC LIMIT ?
    ) a JOIN packets p ON p.id=a.id WHERE length(p.payload_json) <= 65536""", (cutoff, limit))
  for sender, text in rows:
    try:
      evidence = signed_advert_role(json.loads(text))
    except (ValueError, TypeError, RecursionError):
      continue
    if evidence and evidence[0] == sender:
      yield evidence


class Index:
  """Tail committed packet IDs on a dedicated connection, checkpointing in WAL."""

  def __init__(self, db, path, retention, redact):
    self.uri = Path(path).resolve().as_uri()
    self.retention = retention
    self.redact = redact
    self.stop = threading.Event()
    self.indexing = True
    self.error = None
    self.coverage = time.time()
    self.cache = {}
    self.gates = {seconds: threading.Lock() for seconds in (*WINDOWS, retention)}
    self.readers = threading.BoundedSemaphore(2)
    self.checked_at = None
    with db:
      db.execute("""CREATE TABLE IF NOT EXISTS traffic_observations (
        id INTEGER PRIMARY KEY, ts REAL NOT NULL, observer TEXT, name TEXT,
        direction TEXT, kind INTEGER, route TEXT, identity BLOB, hash TEXT, sender TEXT)""")
      db.execute("CREATE INDEX IF NOT EXISTS idx_observation_ts ON traffic_observations(ts)")
      db.execute("""CREATE TABLE IF NOT EXISTS observation_cursor (
        singleton INTEGER PRIMARY KEY, last_id INTEGER, coverage REAL)""")
      db.execute("""INSERT OR IGNORE INTO observation_cursor
        SELECT 1, 0, COALESCE(MIN(ts), ?) FROM packets WHERE ts>=?""",
        (self.coverage, self.coverage - retention))
      # Separate metadata keeps the old ten-column writer rollback-compatible.
      # Replay retained rows once, in the existing bounded worker batches.
      if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='frame_checks'").fetchone():
        db.execute("UPDATE observation_cursor SET last_id=0 WHERE singleton=1")
        db.execute("CREATE TABLE frame_checks (observation INTEGER PRIMARY KEY, status TEXT NOT NULL)")
        db.execute("""CREATE TRIGGER purge_frame_check AFTER DELETE ON traffic_observations
          BEGIN DELETE FROM frame_checks WHERE observation=OLD.id; END""")
    self.worker = threading.Thread(target=self._run, name="traffic-index", daemon=True)
    self.worker.start()

  def close(self):
    self.stop.set()
    self.worker.join(6)
    if self.worker.is_alive():
      raise TimeoutError("Traffic index did not stop")

  def _run(self):
    while not self.stop.is_set():
      try:
        with closing(sqlite3.connect(self.uri + "?mode=rw", uri=True, timeout=1)) as db:
          db.execute("PRAGMA synchronous=NORMAL")
          self._tail(db)
      except Exception as error:
        if not self.error:
          logging.getLogger(__name__).warning("Traffic index retrying: %s", type(error).__name__)
        self.error = type(error).__name__
        self.stop.wait(1)

  def _tail(self, db):
    last, self.coverage = db.execute("SELECT last_id, coverage FROM observation_cursor WHERE singleton=1").fetchone()
    purge_at = 0
    while not self.stop.is_set():
      now = time.time()
      cutoff = now - self.retention
      # Materialize a small batch before verification, so no active reader or
      # writer lock spans any JSON parsing or signature verification.
      rows = db.execute("""SELECT id, ts, topic, node_id, name,
          CASE WHEN substr(topic, -8)='/packets' THEN payload_json END
        FROM packets WHERE id > ? ORDER BY id LIMIT ?""", (last, BATCH)).fetchall()
      entries = [item for row in rows if isinstance(row[1], (int, float)) and row[1] >= cutoff
                 and math.isfinite(row[1]) and (item := _project(row, self.redact))]
      if rows or now >= purge_at:
        if rows:
          last = rows[-1][0]
        self.coverage = max(cutoff, self.coverage)
        with db:
          db.executemany("INSERT OR IGNORE INTO traffic_observations VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (item[:-1] for item in entries))
          db.executemany("INSERT OR REPLACE INTO frame_checks VALUES (?,?)",
                         ((item[0], item[-1]) for item in entries))
          db.execute("UPDATE observation_cursor SET last_id=?, coverage=? WHERE singleton=1",
                     (last, self.coverage))
          if now >= purge_at:
            deleted = db.execute("""DELETE FROM traffic_observations WHERE id IN
              (SELECT id FROM traffic_observations WHERE ts < ? ORDER BY ts LIMIT 1024)""",
              (cutoff,)).rowcount
            purge_at = now + (0 if deleted == 1024 else 30)
      self.error = None
      self.indexing = len(rows) == BATCH
      self.checked_at = now
      self.stop.wait(0.005 if self.indexing or purge_at <= now else 0.4)

  def health(self):
    return {"enabled": True, "running": self.worker.is_alive(), "indexing": self.indexing,
            "last_error": self.error, "checked_at": self.checked_at}

  def read(self):
    db = sqlite3.connect(self.uri + "?mode=ro", uri=True, timeout=1)
    db.execute("PRAGMA query_only=ON")
    db.execute("BEGIN")
    return db


def _rank(counts, names):
  return [{"node_id": key, "name": names.get(key), "packets": count}
          for key, count in counts.most_common(8)]


def _bucket(ts, width):
  return {"ts": ts, "bucket_seconds": width, "total": 0,
          "route_counts": dict.fromkeys(ROUTES, 0), "payload_counts": dict.fromkeys(PAYLOADS, 0)}


def _summary(db, start, end, bins=None, *, through=9223372036854775807):
  seen = {}
  attributed = set()
  observers, directions, types, senders = Counter(), Counter(), Counter(), Counter()
  routes, payloads = dict.fromkeys(ROUTES, 0), dict.fromkeys(PAYLOADS, 0)
  names = {}
  received = defaultdict(Counter)
  last_seen = {}
  last = 0
  frames, remaining = Counter(), Counter()
  query = """SELECT ts, observer, name, direction, kind, route, identity, sender, status
             FROM traffic_observations LEFT JOIN frame_checks ON observation=id WHERE ts >= ? AND ts < ? AND id <= ? ORDER BY ts, id"""
  for ts, observer, name, direction, kind, route, identity, sender, status in db.execute(query, (start, end, through)):
    directions[direction] += 1
    if status and status.startswith("ack:"):
      remaining[status[4:]] += 1
      status = "multi_ack"
    frames[status or "unavailable"] += 1
    category = _payload(kind)
    if observer:
      last_seen[observer] = ts
      received[observer][route] += 1
      received[observer]["payload_" + category] += 1
      observers[observer] += 1
      if name:
        names[observer] = name
    packet = (kind, identity)
    # An abbreviated first upload can be followed by a verifiable copy.
    if sender and packet not in attributed:
      attributed.add(packet)
      senders[sender] += 1
    # Keep only the first known receiving observer and a multi-receiver flag.
    receiver = observer if direction == "rx" else None
    if packet in seen:
      first = seen[packet]
      if receiver and first is not True and receiver != first:
        seen[packet] = True if first else receiver
      continue
    seen[packet] = receiver
    last = ts
    types[TYPES.get(kind, "Other")] += 1
    routes[route] += 1
    payloads[category] += 1
    if bins:
      width = bins[0]["bucket_seconds"]
      bucket = bins[min(len(bins) - 1, int((ts - start) // width))]
      bucket["total"] += 1
      bucket["route_counts"][route] += 1
      bucket["payload_counts"][category] += 1
  total = sum(directions.values())
  unique = len(seen)
  multi = sum(value is True for value in seen.values())
  ranked = _rank(observers, names)
  for item in ranked:
    key = item["node_id"]
    mix = received[key]
    item.update(last_seen=last_seen[key], share=round(100 * item["packets"] / total, 1),
                route_counts={k: mix[k] for k in ROUTES},
                payload_counts={k: mix["payload_" + k] for k in PAYLOADS},
                route_lead=max(ROUTES, key=lambda k: mix[k]),
                payload_lead=max(PAYLOADS, key=lambda k: mix["payload_" + k]))
  return {
    "frames": dict(frames), "ack_remaining": dict(remaining),
    "observations": total, "unique": unique, "repeated": total - unique,
    "observers": len(observers), "multi_observer": multi,
    "avg_observations": round(total / unique, 2) if unique else 0,
    "multi_percent": round(100 * multi / unique, 1) if unique else 0,
    "rx": directions["rx"], "tx": directions["tx"], "unknown": directions["unknown"],
    "types": dict(types), "route_counts": routes, "payload_counts": payloads,
    "top_observers": ranked, "top_originators": _rank(senders, {}),
    "attributed": sum(senders.values()), "last_packet_at": last,
  }


def window(index, seconds, build_bursts):
  if not index:
    return {"enabled": False, "retention_seconds": 0}
  retention = index.retention
  if seconds and seconds not in WINDOWS:
    raise HTTPException(422, "Unsupported traffic window")
  seconds = min(retention, seconds or retention)
  # Six fixed choices plus retention. Do not let a burst of viewers fan out
  # into duplicate full-window reads. Keep detail reads independently bounded.
  if index.error:
    raise HTTPException(503, "Traffic index is recovering")
  gate = index.gates[seconds]
  if not gate.acquire(timeout=4):
    raise HTTPException(503, "Traffic window is busy")
  try:
    saved = index.cache.get(seconds)
    if saved and time.monotonic() < saved[0] and not index.indexing:
      return saved[1]
    if not index.readers.acquire(timeout=0.2):
      raise HTTPException(503, "Traffic readers are busy")
    try:
      result = _window(index, seconds, build_bursts)
    finally:
      index.readers.release()
    if not result["indexing"] and result["current"]["observations"]:
      index.cache[seconds] = (time.monotonic() + 5, result)
    return result
  finally:
    gate.release()


def _window(index, seconds, build_bursts):
  retention = index.retention
  indexing = index.indexing
  with closing(index.read()) as db:
    # Pin the WAL snapshot before choosing the window. The worker can advance
    # the retention boundary while we count a busy window's observations.
    coverage = db.execute("SELECT coverage FROM observation_cursor WHERE singleton=1").fetchone()[0]
    end = time.time()
    start = end - seconds
    width = max(1, math.ceil(seconds / 240))
    bins = [_bucket(start + offset, width) for offset in range(0, seconds, width)]
    current = _summary(db, start, end, bins)
    previous = (_summary(db, start - seconds, start)
                if not indexing and 2 * seconds <= retention and coverage <= start - seconds else None)
  traffic = {"window_seconds": seconds, "history_seconds": seconds,
             "unique_packets_total": current["unique"], "last_packet_at": current["last_packet_at"],
             "packets_per_second": round(current["unique"] / seconds, 3),
             "bucket_seconds": width, "history": bins, "bursts": build_bursts(bins),
             "top_talkers": current["top_observers"]}
  for prefix in ("route", "payload"):
    counts = current[prefix + "_counts"]
    traffic[prefix + "_counts"] = counts
    traffic[prefix + "_rates"] = {key: round(n / seconds, 3) for key, n in counts.items()}
  return {"enabled": True, "indexing": indexing, "seconds": seconds, "start": start, "end": end,
          "retention_seconds": retention, "complete": not indexing and start >= coverage,
          "current": current, "previous": previous, "traffic": traffic}


def interval(index, start, end, limit, before, through=None):
  if not math.isfinite(start) or not math.isfinite(end) or not 0 < end - start <= 3600:
    raise HTTPException(422, "Select a positive interval of at most one hour")
  if not index:
    return {"enabled": False, "packets": []}
  if index.error or not index.readers.acquire(timeout=0.2):
    raise HTTPException(503, "Traffic details temporarily busy")
  try:
    return _interval(index, start, end, limit, before, through)
  finally:
    index.readers.release()


def _interval(index, start, end, limit, before, through):
  now = time.time()
  if before is not None and (through is None or start < now - index.retention):
    raise HTTPException(410, "Snapshot expired. Reopen the interval.")
  start = max(start, now - index.retention)
  end = min(end, now)
  if end < start:
    raise HTTPException(410, "This interval is outside packet retention")
  with closing(index.read()) as db:
    # One WAL snapshot for both the interval rollup and this page. Newest first;
    # the packet ID disambiguates uploads with exactly the same timestamp.
    # A later commit may have an older timestamp than this page. Pin both
    # aggregate and detail to the first page's committed index checkpoint.
    last = db.execute("SELECT last_id FROM observation_cursor WHERE singleton=1").fetchone()[0]
    if through is None:
      through = last
    if through > last or (before is not None and before > through):
      raise HTTPException(410, "Invalid packet snapshot. Reopen the interval.")
    totals = _summary(db, start, end, through=through)
    boundary = ""
    args = [start, end, through]
    if before is not None:
      cursor = db.execute("SELECT ts FROM traffic_observations WHERE id=? AND ts>=? AND ts<?",
                          (before, start, end)).fetchone()
      if not cursor:
        raise HTTPException(410, "Packet cursor expired. Reopen the interval.")
      boundary = " AND (ts,id)<(?,?)"
      args.extend([cursor[0], before])
    query = """SELECT id, ts, observer, name, direction, kind, route, hash, sender
               FROM traffic_observations WHERE ts>=? AND ts<? AND id<=?"""
    rows = db.execute(query + boundary + " ORDER BY ts DESC,id DESC LIMIT ?", [*args, limit + 1]).fetchall()
  packets = [{"id": number, "ts": ts, "node_id": observer, "name": name,
              "direction": direction, "type": TYPES.get(kind, "Other"),
              "route": route, "hash": digest, "originator": sender}
             for number, ts, observer, name, direction, kind, route, digest, sender in rows[:limit]]
  return {"enabled": True, "indexing": index.indexing, "start": start, "end": end,
          "current": totals, "packets": packets, "through": through,
          "next_before": packets[-1]["id"] if len(rows) > limit else None}
