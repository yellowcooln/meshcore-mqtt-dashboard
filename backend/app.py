import asyncio
from contextlib import asynccontextmanager, AsyncExitStack
from html import escape as html_escape
import hashlib
import heapq
import hmac
import json
import math
import os
import re
import sqlite3
import subprocess
import threading
import time
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from typing import Any, Dict, Mapping, Optional, Set

import anyio
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Query, Request, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
import paho.mqtt.client as mqtt

import analyzer
import neighbor_history
import traffic_insights
import packet_writer
import pwa_icons
from live_stream import Delivery, PAGES, Viewer

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(ROOT_DIR, "static")
INDEX_PATH = os.path.join(STATIC_DIR, "index.html")
TRAFFIC_PATH = os.path.join(STATIC_DIR, "traffic.html")
BATTERYINFO_PATH = os.path.join(STATIC_DIR, "batteryinfo.html")
NEIGHBORS_PATH = os.path.join(STATIC_DIR, "neighbors.html")
BATTERYINFO_DECODER_PATH = os.path.join(ROOT_DIR, "scripts", "batteryinfo-decoder.cjs")
DATA_DIR = os.path.join(os.path.dirname(ROOT_DIR), "data")
APP_VERSION = "v1.4.0.1"

MQTT_HOST = os.getenv("MQTT_HOST", "localhost")
MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))
MQTT_USERNAME = os.getenv("MQTT_USERNAME", "")
MQTT_PASSWORD = os.getenv("MQTT_PASSWORD", "")
MQTT_TRANSPORT_RAW = os.getenv("MQTT_TRANSPORT", "tcp").strip().lower()
MQTT_TRANSPORT = (
  "websockets"
  if MQTT_TRANSPORT_RAW in ("websockets", "websocket", "ws")
  else "tcp"
)
MQTT_WS_PATH = os.getenv("MQTT_WS_PATH", "/mqtt")
MQTT_TLS = os.getenv("MQTT_TLS", "false").lower() == "true"
MQTT_TLS_INSECURE = os.getenv("MQTT_TLS_INSECURE", "false").lower() == "true"
MQTT_CA_CERT = os.getenv("MQTT_CA_CERT", "")
MQTT_CLIENT_ID = os.getenv("MQTT_CLIENT_ID", "")

# Support multiple MQTT topics separated by commas.  MQTT_TOPIC_RAW holds
# the raw comma-separated string from the environment. MQTT_TOPICS is a list of
# stripped topic strings. For backwards compatibility, MQTT_TOPIC is set to the
# first topic in the list (if any) so existing code referring to MQTT_TOPIC
# continues to work.
MQTT_TOPIC_RAW = os.getenv("MQTT_TOPIC", "meshcore/#")
MQTT_TOPICS = [t.strip() for t in MQTT_TOPIC_RAW.split(",") if t.strip()]
if MQTT_TOPICS:
  MQTT_TOPIC = MQTT_TOPICS[0]
else:
  MQTT_TOPIC = ""

MQTT_SYS_TOPIC = os.getenv("MQTT_SYS_TOPIC", "$SYS/#")
SYS_TOPICS_ENABLED = os.getenv("SYS_TOPICS_ENABLED", "true").lower() == "true"
DASH_API_TOKEN = os.getenv("DASH_API_TOKEN", "")
DASH_API_TOKEN_HEADER = os.getenv("DASH_API_TOKEN_HEADER", "X-Dashboard-Token")
MQTT_AUTH_TOKEN = os.getenv("MQTT_AUTH_TOKEN", "")
MQTT_AUTH_TOKEN_HEADER = os.getenv("MQTT_AUTH_TOKEN_HEADER", "Authorization")
MQTT_AUTH_TOKEN_SCHEME = os.getenv("MQTT_AUTH_TOKEN_SCHEME", "Bearer")
MQTT_ONLINE_SECONDS = int(os.getenv("MQTT_ONLINE_SECONDS", "300"))
SYS_TOPICS_LIMIT = int(os.getenv("SYS_TOPICS_LIMIT", "200"))
STATS_WINDOW_SECONDS = int(os.getenv("STATS_WINDOW_SECONDS", "60"))
DASH_TITLE = os.getenv("DASH_TITLE", "MQTT Observatory")
DASH_DESCRIPTION = "Live node presence, roles, and broker telemetry."
TRAFFIC_DESCRIPTION = "Live unique packet rates by route and packet type."
BATTERYINFO_DESCRIPTION = "Decoded #batteryinfo chat telemetry across retained packet history."
NEIGHBORS_DESCRIPTION = "Live observer neighbor topology, signal quality, and flood scopes."
BATTERYINFO_ENABLED = os.getenv("BATTERYINFO_ENABLED", "false").lower() == "true"
BATTERYINFO_CHANNEL_NAME = os.getenv("BATTERYINFO_CHANNEL_NAME", "batteryinfo").strip()
BATTERYINFO_SHOW_CHANNEL_NAME = os.getenv("BATTERYINFO_SHOW_CHANNEL_NAME", "false").lower() == "true"
BATTERYINFO_RETENTION_SECONDS = max(0, int(os.getenv("BATTERYINFO_RETENTION_SECONDS", "172800")))
DASH_LOGO_URL = os.getenv("DASH_LOGO_URL", "").strip()
DASH_BROKER_HOST = os.getenv("DASH_BROKER_HOST", "").strip()
BATTERYINFO_CHANNEL_KEY = os.getenv("BATTERYINFO_CHANNEL_KEY", "").strip().lower()
DASH_EXTERNAL_URL_RAW = os.getenv("DASH_EXTERNAL_URL", "").strip()
_external_url_parsed = urlparse(DASH_EXTERNAL_URL_RAW) if DASH_EXTERNAL_URL_RAW else None
if (
  _external_url_parsed
  and _external_url_parsed.scheme in ("http", "https")
  and _external_url_parsed.netloc
):
  DASH_EXTERNAL_URL = DASH_EXTERNAL_URL_RAW
else:
  DASH_EXTERNAL_URL = ""
DASH_EXTERNAL_LABEL = (os.getenv("DASH_EXTERNAL_LABEL", "External").strip() or "External")
ROLE_OVERRIDES_FILE = os.getenv(
  "ROLE_OVERRIDES_FILE", os.path.join(DATA_DIR, "device_roles.json")
)
PACKET_DB_PATH = os.getenv("PACKET_DB_PATH", os.path.join(DATA_DIR, "packets.db"))
PACKET_RETENTION_RAW = int(os.getenv("PACKET_RETENTION_SECONDS", "7200"))
PACKET_RETENTION_SECONDS = max(0, min(PACKET_RETENTION_RAW, 86400))
NODE_PURGE_SECONDS = int(os.getenv("NODE_PURGE_SECONDS", "3600"))

NODE_ID_KEYS = (
  "device_id",
  "deviceId",
  "node_id",
  "nodeId",
  "id",
  "pubkey",
  "client_id",
  "clientId",
  "origin_id",
  "originId",
  "sender",
  "from",
  "source",
  "uid",
  "mac",
  "macAddress",
  "serial",
  "callsign",
)
NAME_KEYS = (
  "name",
  "nodeName",
  "deviceName",
  "displayName",
  "label",
  "alias",
  "callsign",
  "origin",
  "originName",
  "origin_name",
)
ROLE_KEYS = ("role", "deviceRoleName", "deviceRole", "nodeRole")
DETAIL_KEYS = (
  "battery",
  "batteryPct",
  "batteryPercent",
  "voltage",
  "rssi",
  "snr",
  "temp",
  "temperature",
  "humidity",
  "pressure",
  "uptime",
  "firmware",
  "version",
  "model",
  "vendor",
  "lat",
  "lon",
  "alt",
  "location",
)
DETAIL_SKIP_KEYS = {
  *ROLE_KEYS,
  "raw",
  "packet",
  "packets",
  "payload",
  "data",
  "jwt",
  "jwt_payload",
  "origin_id",
  "originId",
  "device_id",
  "deviceId",
  "node_id",
  "nodeId",
}
NESTED_CONTAINERS = (
  "device",
  "node",
  "meta",
  "header",
  "info",
  "status",
  "payload",
  "data",
  "message",
)
TOPIC_SUFFIXES = set(
  (
    "status",
    "state",
    "telemetry",
    "metrics",
    "event",
    "events",
    "position",
    "location",
    "battery",
    "rx",
    "tx",
    "uplink",
    "downlink",
    "internal",
    "packets",
    "neighbors",
  )
)
ROLE_MAP = {"1": "companion", "2": "repeater", "3": "room", "4": "sensor"}
ROLE_ALIASES = {
  "relay": "repeater", "router": "repeater", "portable": "companion",
  "chat": "companion", "roomserver": "room",
}
# These identify a specific application, not a generic MQTT transport or board.
ROLE_PRODUCTS = {"openhop-repeater": "repeater", "pymc-repeater": "repeater"}
SENSITIVE_DETAIL_KEYS = {
  "ip",
  "ipaddress",
  "ipaddr",
  "publicip",
  "privateip",
  "clientip",
  "remoteip",
  "sourceip",
  "destip",
  "destinationip",
  "recentip",
  "recentips",
  "mac",
  "macaddress",
}
IPV4_REDACTION_EXEMPT_KEYS = {
  "clientversion",
}
IPV4_PATTERN = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
MAC_PATTERN = re.compile(r"\b[0-9A-Fa-f]{2}(?::|-){5}[0-9A-Fa-f]{2}\b")
BATTERYINFO_BATTERY_PATTERN = re.compile(
  r"battery\s*=\s*(?P<volts>-?\d+(?:\.\d+)?)v\s+(?P<percent>\d{1,3})%",
  re.IGNORECASE,
)
BATTERYINFO_TEMP_PATTERN = re.compile(r"temp\s*=\s*(?P<value>na|-?\d+(?:\.\d+)?)c", re.IGNORECASE)
BATTERYINFO_HUM_PATTERN = re.compile(r"hum\s*=\s*(?P<value>na|-?\d+(?:\.\d+)?)%", re.IGNORECASE)
BATTERYINFO_PRESS_PATTERN = re.compile(r"press\s*=\s*(?P<value>na|-?\d+(?:\.\d+)?)hpa", re.IGNORECASE)
BATTERYINFO_ALT_PATTERN = re.compile(r"alt\s*=\s*(?P<value>na|-?\d+(?:\.\d+)?)m", re.IGNORECASE)

@asynccontextmanager
async def lifespan(application):
  global delivery, role_overrides, started_at
  started_at = time.monotonic()
  print(f"[mqtt-dashboard] Starting {APP_VERSION}", flush=True)
  delivery = Delivery()
  application.state.stopping = asyncio.Event()
  application.state.icons = pwa_icons.IconCache()
  role_overrides = _load_role_overrides()
  advert_roles.clear()
  try:
    _init_packet_db()
    _load_name_cache()
    _load_neighbor_snapshots()
    _load_traffic_events()
    _start_decoder()
    _load_batteryinfo_events()
    async with AsyncExitStack() as stack:
      application.state.insights = None
      if packet_db is not None and PACKET_RETENTION_SECONDS > 0:
        insights = traffic_insights.Index(packet_db, PACKET_DB_PATH, PACKET_RETENTION_SECONDS, _redact_sensitive_text)
        application.state.insights = insights
        stack.push_async_callback(asyncio.to_thread, insights.close)
        now = time.time()
        for evidence in traffic_insights.recent_advert_roles(packet_db, now - _advert_role_ttl(), ADVERT_ROLE_LIMIT):
          _remember_advert(evidence, now)
      if packet_db is not None:
        await stack.enter_async_context(neighbor_history.maintenance(packet_db, packet_db_lock))
      _start_writer()
      application.state.broadcast_task = asyncio.create_task(_broadcast_worker())
      stack.push_async_callback(_stop_broadcast)
      stack.push_async_callback(asyncio.to_thread, stop_mqtt)
      start_mqtt()
      yield
  finally:
    # Do not close a shared connection if a worker is still draining it.
    try:
      await asyncio.to_thread(_stop_decoder)
    finally:
      await asyncio.to_thread(_stop_writer)
    _close_packet_db()


app = FastAPI(lifespan=lifespan)
app.add_api_route("/beacon/node/{public_key}", analyzer.beacon_node, methods=["GET"], include_in_schema=False)
started_at = time.monotonic()
callback_errors = 0
last_rx_at = None
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

state_lock = threading.Lock()
# Serialize the hand-off from a snapshot to a live subscription with ingest.
# Network writes and SQLite queries from HTTP never hold this lock.
ingest_gate = threading.RLock()
delivery = Delivery()

mqtt_client: Optional[mqtt.Client] = None
packet_db: Optional[sqlite3.Connection] = None
packet_db_lock = threading.Lock()
last_packet_purge = 0.0
name_cache: Dict[str, str] = {}

role_overrides: Dict[str, str] = {}
advert_roles = OrderedDict()
ADVERT_ROLE_LIMIT = 2048
template_html_cache: Dict[str, str] = {}
TRAFFIC_ROUTE_KEYS = ("flood", "direct", "other")
TRAFFIC_PAYLOAD_KEYS = ("trace", "advert", "message", "other")
TRAFFIC_HISTORY_SECONDS = (
  PACKET_RETENTION_SECONDS if PACKET_RETENTION_SECONDS > 0 else max(180, STATS_WINDOW_SECONDS)
)
TRAFFIC_CHART_BUCKETS = 240
TRAFFIC_TOP_TALKERS_LIMIT = 8
TRAFFIC_BURST_LIMIT = 6
TRAFFIC_DRILLDOWN_LIMIT = 200

traffic_events = deque()
traffic_identity_queue = deque()
traffic_identity_seen: Dict[str, float] = {}
traffic_packets_total = 0
last_traffic_packet_at = 0.0

@dataclass
class NodeState:
  node_id: str
  name: Optional[str] = None
  role: Optional[str] = None
  role_source: Optional[str] = None
  last_seen: float = 0.0
  first_seen: float = 0.0
  last_topic: str = ""
  last_payload_preview: str = ""
  message_count: int = 0
  details: Dict[str, Any] = field(default_factory=dict)
  reported_role: Optional[str] = None
  product_role: Optional[str] = None

  def to_dict(self, now: float) -> Dict[str, Any]:
    last_seen = self.last_seen or 0.0
    return {
      "node_id": self.node_id,
      "name": self.name,
      "role": self.role,
      "role_source": self.role_source,
      "last_seen": last_seen,
      "first_seen": self.first_seen,
      "last_topic": self.last_topic,
      "last_payload_preview": self.last_payload_preview,
      "message_count": self.message_count,
      "details": self.details.copy(),
      "online": bool(last_seen and (now - last_seen) <= MQTT_ONLINE_SECONDS),
    }

nodes: Dict[str, NodeState] = {}
neighbor_snapshots: Dict[str, Dict[str, Any]] = {}
sys_topics: Dict[str, Dict[str, Any]] = {}
message_times = deque()
message_total = 0
last_message_at = 0.0
last_sys_at = 0.0
broker_state: Dict[str, Any] = {
  "connected": False,
  "last_connect": 0.0,
  "last_disconnect": 0.0,
  "last_error": "",
  "host": MQTT_HOST,
  "display_host": DASH_BROKER_HOST or MQTT_HOST,
  "port": MQTT_PORT,
  "transport": MQTT_TRANSPORT,
  "ws_path": MQTT_WS_PATH,
  "tls": MQTT_TLS,
  # Store the raw comma-separated topic string to reflect all subscribed topics
  "topic": MQTT_TOPIC_RAW,
  "sys_topic": MQTT_SYS_TOPIC,
  "sys_topics_enabled": SYS_TOPICS_ENABLED,
  "api_token_enabled": bool(DASH_API_TOKEN),
  "client_id": MQTT_CLIENT_ID,
  "title": DASH_TITLE,
  "external_url": DASH_EXTERNAL_URL,
  "external_label": DASH_EXTERNAL_LABEL,
  "online_seconds": MQTT_ONLINE_SECONDS,
  "stats_window_seconds": STATS_WINDOW_SECONDS,
  "auth_mode": (
    "token"
    if MQTT_AUTH_TOKEN
    else ("userpass" if MQTT_USERNAME else "none")
  ),
  "packet_retention_seconds": PACKET_RETENTION_SECONDS,
}


def _sanitize_text(value: str, limit: int = 160) -> str:
  if not value:
    return ""
  cleaned = value.replace("\n", " ").replace("\r", " ")
  if len(cleaned) <= limit:
    return cleaned
  return f"{cleaned[:limit - 3]}..."


def _load_index_template() -> str:
  return _load_html_template(INDEX_PATH)


def _load_html_template(path: str) -> str:
  cached = template_html_cache.get(path)
  if cached is None:
    with open(path, "r", encoding="utf-8") as handle:
      cached = handle.read()
    template_html_cache[path] = cached
  return cached


def _resolve_favicon(public_url: str) -> Dict[str, str]:
  content_type = pwa_icons.logo_type(DASH_LOGO_URL)
  return {"url": urljoin(public_url, DASH_LOGO_URL) if content_type else "", "content_type": content_type}


def _batteryinfo_channel_label() -> str:
  raw_label = (BATTERYINFO_CHANNEL_NAME or "").strip()
  if not raw_label:
    raw_label = "batteryinfo"
  return raw_label if raw_label.startswith("#") else f"#{raw_label}"


def _format_retention_text(seconds: int, compact: bool = False) -> str:
  seconds = max(0, int(seconds or 0))
  if seconds % 3600 == 0 and seconds >= 3600:
    hours = seconds // 3600
    return f"{hours}h" if compact else f"{hours} hour{'s' if hours != 1 else ''}"
  if seconds % 86400 == 0 and seconds >= 86400:
    days = seconds // 86400
    return f"{days}d" if compact else f"{days} day{'s' if days != 1 else ''}"
  if seconds % 60 == 0 and seconds >= 60:
    minutes = seconds // 60
    return f"{minutes}m" if compact else f"{minutes} minute{'s' if minutes != 1 else ''}"
  return f"{seconds}s" if compact else f"{seconds} seconds"


def _render_html(
  path: str,
  title_text: str,
  description_text: str,
  public_url: str,
  extra_replacements: Optional[Dict[str, str]] = None,
) -> str:
  template = _load_html_template(path)
  title = html_escape(title_text, quote=True)
  description = html_escape(description_text, quote=True)
  url = html_escape(public_url, quote=True)
  favicon = _resolve_favicon(public_url)
  favicon_tags = ""
  if favicon["url"]:
    favicon_url = html_escape(favicon["url"], quote=True)
    favicon_type = html_escape(favicon["content_type"], quote=True)
    favicon_tags = (
      f'<link rel="icon" type="{favicon_type}" href="{favicon_url}" />'
    )
  external_link = ""
  if DASH_EXTERNAL_URL:
    external_url = html_escape(DASH_EXTERNAL_URL, quote=True)
    external_label = html_escape(DASH_EXTERNAL_LABEL or "External", quote=True)
    external_link = (
      f'<a class="github-link" id="external-link" href="{external_url}" '
      f'target="_blank" rel="noopener">{external_label}</a>'
    )
  provider, root = analyzer.selected()
  node_base = "/beacon/node/" if provider == "Beacon" else (root + "#/nodes/" if root else "")
  rendered = template.replace("__APP_VERSION__", APP_VERSION)
  rendered = rendered.replace("__ANALYZER__", provider)
  rendered = rendered.replace("__NODE_BASE__", html_escape(node_base, quote=True))
  rendered = rendered.replace("__PACKET_BASE__", html_escape(root, quote=True))
  rendered = rendered.replace("__DASH_TITLE__", title)
  rendered = rendered.replace("__DASH_DESCRIPTION__", description)
  rendered = rendered.replace("__DASH_URL__", url)
  rendered = rendered.replace("__DASH_EXTERNAL_LINK__", external_link)
  for key, value in (extra_replacements or {}).items():
    rendered = rendered.replace(key, value)
  rendered = rendered.replace("__DASH_FAVICON_TAGS__", favicon_tags)
  app_name = html_escape(DASH_TITLE.strip() or "MQTT Observatory", quote=True)
  touch_icon = pwa_icons.icon_url(pwa_icons.APPLE, DASH_LOGO_URL, APP_VERSION)
  pwa_head = (
    '  <link rel="manifest" href="/manifest.webmanifest" />\n'
    '    <meta name="theme-color" content="#09111b" />\n'
    '    <meta name="mobile-web-app-capable" content="yes" />\n'
    '    <meta name="apple-mobile-web-app-capable" content="yes" />\n'
    f'    <meta name="apple-mobile-web-app-title" content="{app_name}" />\n'
    f'    <link rel="apple-touch-icon" sizes="180x180" href="{touch_icon}" />\n'
    f'    <script defer src="/static/pwa/install.js?v={APP_VERSION}"></script>\n'
  )
  return rendered.replace("</head>", pwa_head + "  </head>", 1)


def _render_index_html(public_url: str) -> str:
  battery_link = ""
  if BATTERYINFO_ENABLED:
    battery_link = '<a class="github-link" href="/batteryinfo">Battery</a>'
  return _render_html(
    INDEX_PATH,
    DASH_TITLE,
    DASH_DESCRIPTION,
    public_url,
    {
      "__BATTERY_INDEX_LINK__": battery_link,
      "__NEIGHBORS_INDEX_LINK__": '<a class="github-link" href="/neighbors">Neighbors</a>',
    },
  )


def _render_traffic_html(public_url: str) -> str:
  traffic_title = f"{DASH_TITLE} Traffic"
  battery_link = ""
  if BATTERYINFO_ENABLED:
    battery_link = '<a class="nav-link" href="/batteryinfo">Battery</a>'
  return _render_html(
    TRAFFIC_PATH,
    traffic_title,
    TRAFFIC_DESCRIPTION,
    public_url,
    {"__BATTERY_NAV_LINK__": battery_link},
  )


def _render_neighbors_html(public_url: str) -> str:
  neighbors_title = f"{DASH_TITLE} Neighbors"
  battery_link = ""
  if BATTERYINFO_ENABLED:
    battery_link = '<a class="nav-link" href="/batteryinfo">Battery</a>'
  return _render_html(
    NEIGHBORS_PATH,
    neighbors_title,
    NEIGHBORS_DESCRIPTION,
    public_url,
    {"__BATTERY_NAV_LINK__": battery_link},
  )


def _render_batteryinfo_html(public_url: str) -> str:
  batteryinfo_title = f"{DASH_TITLE} Battery Info"
  channel_label = html_escape(_batteryinfo_channel_label(), quote=False)
  retention_long = _format_retention_text(BATTERYINFO_RETENTION_SECONDS, compact=False)
  retention_short = _format_retention_text(BATTERYINFO_RETENTION_SECONDS, compact=True)
  if BATTERYINFO_SHOW_CHANNEL_NAME:
    subtitle = (
      "Decoded battery telemetry from the retained "
      f'<span class="mono">{channel_label}</span> channel over the last {retention_long}.'
    )
    latest_nodes_sub = (
      "Most recent decoded value set for each sender posting into "
      f'<span class="mono">{channel_label}</span>.'
    )
  else:
    subtitle = f"Decoded battery telemetry from the retained battery channel over the last {retention_long}."
    latest_nodes_sub = "Most recent decoded value set for each sender posting into the battery channel."
  return _render_html(
    BATTERYINFO_PATH,
    batteryinfo_title,
    BATTERYINFO_DESCRIPTION,
    public_url,
    {
      "__BATTERY_ACTIVE_LINK__": '<a class="nav-link" href="/batteryinfo" data-active="true">Battery</a>',
      "__BATTERYINFO_SUBTITLE__": subtitle,
      "__BATTERYINFO_LATEST_NODES_SUB__": latest_nodes_sub,
      "__BATTERYINFO_RETENTION_SHORT__": html_escape(retention_short, quote=True),
      "__BATTERYINFO_FOOTER_RETENTION__": html_escape(retention_long, quote=True),
    },
  )


def _parse_channel_secret(raw_value: str) -> Optional[str]:
  cleaned = raw_value.strip().lower() if isinstance(raw_value, str) else ""
  return cleaned if re.fullmatch(r"[0-9a-f]{32}", cleaned) else None


def _normalize_key(value: str) -> str:
  if not value:
    return ""
  return "".join(ch for ch in value.lower() if ch.isalnum())


def _is_sensitive_key(key: str) -> bool:
  normalized = _normalize_key(key)
  return normalized in SENSITIVE_DETAIL_KEYS


def _redact_sensitive_text(value: str, key_hint: Optional[str] = None) -> str:
  if not value:
    return ""
  normalized_hint = _normalize_key(key_hint or "")
  redacted = value
  if normalized_hint not in IPV4_REDACTION_EXEMPT_KEYS:
    redacted = IPV4_PATTERN.sub("[redacted-ip]", redacted)
  redacted = MAC_PATTERN.sub("[redacted-mac]", redacted)
  return redacted


def _redact_sensitive_payload(value: Any, key_hint: Optional[str] = None) -> Any:
  if key_hint and _is_sensitive_key(key_hint):
    return "[redacted]"
  if isinstance(value, dict):
    sanitized: Dict[str, Any] = {}
    for key, nested_value in value.items():
      sanitized[key] = _redact_sensitive_payload(nested_value, key)
    return sanitized
  if isinstance(value, list):
    return [_redact_sensitive_payload(item, key_hint) for item in value]
  if isinstance(value, str):
    return _redact_sensitive_text(value, key_hint)
  return value


def _redact_payload_json_text(value: str) -> str:
  if not value:
    return ""
  try:
    parsed = json.loads(value)
  except json.JSONDecodeError:
    return _redact_sensitive_text(value)
  redacted = _redact_sensitive_payload(parsed)
  return json.dumps(redacted, ensure_ascii=True)


def _extract_bearer_token(value: Optional[str]) -> Optional[str]:
  if not value:
    return None
  parts = value.split(" ", 1)
  if len(parts) != 2:
    return None
  if parts[0].strip().lower() != "bearer":
    return None
  token = parts[1].strip()
  return token or None


def _is_api_token_valid(candidate: Optional[str]) -> bool:
  if not DASH_API_TOKEN:
    return True
  if not candidate:
    return False
  return hmac.compare_digest(candidate, DASH_API_TOKEN)


def _is_api_authorized(headers: Mapping[str, str], query_params: Mapping[str, str]) -> bool:
  if not DASH_API_TOKEN:
    return True
  header_token = headers.get(DASH_API_TOKEN_HEADER)
  if _is_api_token_valid(header_token):
    return True
  bearer_token = _extract_bearer_token(headers.get("authorization"))
  if _is_api_token_valid(bearer_token):
    return True
  query_token = query_params.get("token")
  return _is_api_token_valid(query_token)


def _is_protected_path(path: str) -> bool:
  return path in ("/snapshot", "/stats", "/packets", "/neighbors/data")


def _coerce_sys_value(text: str) -> Any:
  stripped = text.strip()
  if not stripped:
    return ""
  try:
    return int(stripped)
  except ValueError:
    pass
  try:
    return float(stripped)
  except ValueError:
    return stripped


def _decode_payload(payload: bytes) -> Dict[str, Any]:
  text = payload.decode("utf-8", errors="replace") if payload else ""
  payload_obj: Optional[Any] = None
  stripped = text.strip()
  if stripped.startswith("{") or stripped.startswith("["):
    try:
      payload_obj = json.loads(stripped)
      payload_obj = _redact_sensitive_payload(payload_obj)
      text = json.dumps(payload_obj, ensure_ascii=True)
    except json.JSONDecodeError:
      payload_obj = None
      text = _redact_sensitive_text(text)
  else:
    text = _redact_sensitive_text(text)
  return {
    "text": text,
    "json": payload_obj,
  }


def _normalize_pubkey(value: Any) -> Optional[str]:
  if not isinstance(value, str):
    return None
  cleaned = value.strip().lower()
  return cleaned if re.fullmatch(r"[0-9a-f]{64}", cleaned) else None


def _neighbors_observer_from_topic(topic: str) -> Optional[str]:
  segments = [segment for segment in topic.split("/") if segment]
  if len(segments) != 4 or segments[0] != "meshcore" or segments[3] != "neighbors":
    return None
  return _normalize_pubkey(segments[2])


def _normalize_scopes(value: Any) -> list[str]:
  if not isinstance(value, str):
    return []
  scopes = []
  seen = set()
  for raw_scope in value.split(","):
    scope = raw_scope.strip()
    if not scope or scope in seen:
      continue
    scopes.append(scope[:96])
    seen.add(scope)
    if len(scopes) >= 32:
      break
  return scopes


def _normalize_neighbors_snapshot(
  topic: str,
  payload: Any,
  received_at: float,
) -> Optional[Dict[str, Any]]:
  topic_observer_id = _neighbors_observer_from_topic(topic)
  if not topic_observer_id or not isinstance(payload, dict):
    return None

  payload_observer_id = _normalize_pubkey(payload.get("origin_id"))
  if topic_observer_id and payload_observer_id and topic_observer_id != payload_observer_id:
    return None
  observer_id = topic_observer_id or payload_observer_id
  if not observer_id:
    return None

  raw_neighbors = payload.get("neighbors")
  if not isinstance(raw_neighbors, list):
    return None

  normalized_neighbors = []
  seen_neighbors = set()
  allowed_statuses = {"responded", "timeout", "send_failed"}
  for raw_neighbor in raw_neighbors[:100]:
    if not isinstance(raw_neighbor, dict):
      continue
    pubkey = _normalize_pubkey(raw_neighbor.get("pubkey"))
    if not pubkey or pubkey == observer_id or pubkey in seen_neighbors:
      continue
    raw_snr = raw_neighbor.get("snr")
    raw_heard_secs_ago = raw_neighbor.get("heard_secs_ago")
    if isinstance(raw_snr, bool) or not isinstance(raw_snr, (str, int, float)):
      continue
    if isinstance(raw_heard_secs_ago, bool) or not isinstance(raw_heard_secs_ago, (str, int, float)):
      continue
    if isinstance(raw_heard_secs_ago, float) and not raw_heard_secs_ago.is_integer():
      continue
    try:
      snr = float(raw_snr)
      heard_secs_ago = int(raw_heard_secs_ago)
    except (TypeError, ValueError, OverflowError):
      continue
    if not math.isfinite(snr) or heard_secs_ago < 0:
      continue
    status = str(raw_neighbor.get("status") or "").strip().lower()
    if status not in allowed_statuses:
      status = "unknown"
    normalized_neighbors.append(
      {
        "pubkey": pubkey,
        "snr": round(snr, 2),
        "heard_secs_ago": heard_secs_ago,
        "heard_at": max(0.0, received_at - heard_secs_ago),
        "scopes": _normalize_scopes(raw_neighbor.get("scopes")),
        "status": status,
      }
    )
    seen_neighbors.add(pubkey)

  self_info = payload.get("self")
  self_scopes = self_info.get("scopes") if isinstance(self_info, dict) else ""
  origin = payload.get("origin")
  if not isinstance(origin, str):
    origin = ""
  source_timestamp = payload.get("timestamp")
  if not isinstance(source_timestamp, str):
    source_timestamp = ""
  source_timestamp = source_timestamp.strip()[:80]
  reported_at = float(received_at)
  if source_timestamp:
    try:
      parsed_timestamp = datetime.fromisoformat(source_timestamp.replace("Z", "+00:00"))
      if parsed_timestamp.tzinfo is None:
        parsed_timestamp = parsed_timestamp.replace(tzinfo=timezone.utc)
      source_epoch = parsed_timestamp.timestamp()
      if 1_577_836_800 <= source_epoch <= reported_at + 86_400:
        reported_at = source_epoch
    except (ValueError, OverflowError, OSError):
      pass

  for neighbor in normalized_neighbors:
    neighbor["heard_at"] = max(0.0, reported_at - neighbor["heard_secs_ago"])

  return {
    "observer_id": observer_id,
    "origin": origin.strip()[:120],
    "topic": topic,
    "source_timestamp": source_timestamp,
    "reported_at": reported_at,
    "received_at": float(received_at),
    "scopes": _normalize_scopes(self_scopes),
    "neighbors": normalized_neighbors,
  }


def _build_neighbors_topology() -> Dict[str, Any]:
  now = time.time()
  with state_lock:
    snapshots = list(neighbor_snapshots.values())
    node_names = {
      node_id: node.name
      for node_id, node in nodes.items()
      if node.name
    }
    cached_names = dict(name_cache)

  observers = []
  devices: Dict[str, Dict[str, Any]] = {}
  links = []
  observer_ids = {snapshot["observer_id"] for snapshot in snapshots}
  responded = 0
  unresolved = 0
  last_update = 0.0

  for snapshot in sorted(snapshots, key=lambda item: item["observer_id"]):
    observer_id = snapshot["observer_id"]
    origin = snapshot.get("origin") or node_names.get(observer_id) or cached_names.get(observer_id) or ""
    received_at = float(snapshot.get("received_at") or 0.0)
    reported_at = float(snapshot.get("reported_at") or received_at)
    last_update = max(last_update, reported_at)
    observers.append(
      {
        "observer_id": observer_id,
        "origin": origin,
        "topic": snapshot.get("topic") or "",
        "source_timestamp": snapshot.get("source_timestamp") or "",
        "reported_at": reported_at,
        "received_at": received_at,
        "scopes": list(snapshot.get("scopes") or []),
        "neighbor_count": len(snapshot.get("neighbors") or []),
      }
    )
    observer_device = devices.setdefault(
      observer_id,
      {
        "device_id": observer_id,
        "name": origin,
        "kind": "observer",
        "observer_count": 0,
      },
    )
    observer_device["kind"] = "observer"
    if origin:
      observer_device["name"] = origin
    for neighbor in snapshot.get("neighbors") or []:
      neighbor_id = neighbor["pubkey"]
      status = neighbor.get("status") or "unknown"
      if status == "responded":
        responded += 1
      else:
        unresolved += 1
      link = {
        "observer_id": observer_id,
        "neighbor_id": neighbor_id,
        "snr": neighbor.get("snr"),
        "heard_secs_ago": neighbor.get("heard_secs_ago"),
        "heard_at": neighbor.get("heard_at"),
        "scopes": list(neighbor.get("scopes") or []),
        "status": status,
        "reported_at": reported_at,
        "received_at": received_at,
      }
      links.append(link)
      device = devices.setdefault(
        neighbor_id,
        {
          "device_id": neighbor_id,
          "name": node_names.get(neighbor_id) or cached_names.get(neighbor_id) or "",
          "kind": "observer" if neighbor_id in observer_ids else "neighbor",
          "observer_count": 0,
        },
      )
      device["observer_count"] += 1

  links.sort(key=lambda item: (item["observer_id"], item["neighbor_id"]))
  device_list = sorted(
    devices.values(),
    key=lambda item: (item["kind"] != "observer", (item["name"] or item["device_id"]).lower()),
  )
  return {
    "generated_at": now,
    "observers": observers,
    "devices": device_list,
    "links": links,
    "stats": {
      "observers": len(observers),
      "devices": len(device_list),
      "links": len(links),
      "responded": responded,
      "unresolved": unresolved,
      "last_update": last_update,
    },
  }


def _find_value(payload: Any, keys: tuple) -> Optional[Any]:
  if not isinstance(payload, dict):
    return None
  for key in keys:
    if key in payload:
      value = payload.get(key)
      if value is not None:
        return value
  for container_key in NESTED_CONTAINERS:
    container = payload.get(container_key)
    if isinstance(container, dict):
      for key in keys:
        if key in container:
          value = container.get(key)
          if value is not None:
            return value
  return None


def _normalize_role(value: Any, *, override=False) -> Optional[str]:
  if isinstance(value, bool) or not isinstance(value, (str, int, float)):
    return None
  if isinstance(value, float):
    if not value.is_integer():
      return None
    value = int(value)
  cleaned = str(value).strip().lower()
  if cleaned in ROLE_MAP.values():
    return cleaned
  role = ROLE_MAP.get(cleaned) or ROLE_ALIASES.get(re.sub(r"[ _-]", "", cleaned))
  if not role and override and isinstance(value, str):
    return cleaned or None  # operator-defined labels are allowed only here
  return role


def _extract_node_id(payload: Any, topic: str) -> Optional[str]:
  value = _find_value(payload, NODE_ID_KEYS)
  if value is not None:
    if isinstance(value, (int, float)):
      return str(int(value))
    if isinstance(value, str):
      cleaned = value.strip()
      if cleaned:
        return cleaned
  segments = [segment for segment in topic.split("/") if segment]
  if segments:
    candidate = segments[-1]
    if candidate in TOPIC_SUFFIXES and len(segments) > 1:
      candidate = segments[-2]
    if 0 < len(candidate) <= 64:
      return candidate
  return None


def _extract_name(payload: Any) -> Optional[str]:
  value = _find_value(payload, NAME_KEYS)
  if isinstance(value, (int, float)):
    return str(int(value))
  if isinstance(value, str):
    cleaned = value.strip()
    return cleaned or None
  return None


def _is_device_report(topic, node_id):
  # Forwarded packets describe other devices. Their metadata is not a report
  # of the receiving node's own role.
  parts = topic.rstrip("/").split("/")
  if parts[-1].lower() not in ("status", "state", "telemetry", "info"):
    return False
  owner = _normalize_pubkey(parts[-2]) if len(parts) > 1 else None
  return not owner or owner == _normalize_pubkey(node_id)


def _extract_role(payload, node_id):
  for report in (payload, payload.get("status"), payload.get("device"), payload.get("node")):
    if not isinstance(report, dict):
      continue
    if any(str(report[k]).strip().lower() != node_id.lower() for k in
           ("node_id", "nodeId", "device_id", "deviceId", "pubkey", "origin_id", "originId", "id")
           if report.get(k) is not None):
      continue
    for key in ROLE_KEYS:
      role = _normalize_role(report.get(key))
      if role:
        return role
  return None


def _infer_role_from_payload(topic: str, payload: Any) -> Optional[str]:
  if not isinstance(payload, dict) or not _is_device_report(topic, _extract_node_id(payload, topic)):
    return None
  for field in ("model", "client_version", "firmware_version"):
    value = payload.get(field)
    if not isinstance(value, str):
      continue
    product = value.strip().lower().split("/", 1)[0].replace("_", "-").replace(" ", "-")
    if product in ROLE_PRODUCTS:
      return ROLE_PRODUCTS[product]
  return None


def _refresh_role(node):
  key = _normalize_pubkey(node.node_id) or node.node_id
  override = role_overrides.get(key)
  if override:
    node.role, node.role_source = override, "override"
  elif node.reported_role:
    node.role, node.role_source = node.reported_role, "payload"
  elif key in advert_roles:
    node.role, node.role_source = advert_roles[key][1], "signed_advert"
  elif node.product_role:
    node.role, node.role_source = node.product_role, "payload_hint"
  else:
    node.role, node.role_source = None, None


def _advert_role_ttl():
  # No disk retention: keep only a short in-memory record for live nodes.
  return min(PACKET_RETENTION_SECONDS or 3600, 86400)


def _remember_advert(evidence, now):
  key, stamp, kind = evidence
  role = ROLE_MAP.get(str(kind))
  if not role or not now - _advert_role_ttl() < stamp <= now + 300:
    return set()
  previous = advert_roles.get(key)
  if previous and stamp <= previous[0]:
    return set()
  advert_roles[key] = (stamp, role)
  advert_roles.move_to_end(key)
  changed = {key} if not previous or previous[1] != role else set()
  if len(advert_roles) > ADVERT_ROLE_LIMIT:
    changed.add(advert_roles.popitem(last=False)[0])
  return changed


def _publish_role_changes(keys, now):
  # Do not make a station online or change its message count just because
  # another station heard it. Only refresh already present matching nodes.
  if not keys:
    return
  updates = []
  with state_lock:
    for node in nodes.values():
      if node.node_id.lower() not in keys:
        continue
      old = node.role, node.role_source
      _refresh_role(node)
      if old != (node.role, node.role_source):
        updates.append(node.to_dict(now))
  for update in updates:
    _queue_broadcast({"type": "node_update", "node": update})


def _expire_advert_roles(now):
  cutoff = now - _advert_role_ttl()
  expired = {key for key, (stamp, _) in advert_roles.items() if stamp <= cutoff}
  for key in expired:
    del advert_roles[key]
  _publish_role_changes(expired, now)


def _extract_details(payload: Any) -> Dict[str, Any]:
  if not isinstance(payload, dict):
    return {}
  details: Dict[str, Any] = {}
  for key in DETAIL_KEYS:
    if _is_sensitive_key(key):
      continue
    value = payload.get(key)
    if value is None:
      continue
    if isinstance(value, (str, int, float, bool)):
      details[key] = _redact_sensitive_text(value, key) if isinstance(value, str) else value
  for key, value in payload.items():
    if key in DETAIL_SKIP_KEYS:
      continue
    if _is_sensitive_key(key):
      continue
    if key in details:
      continue
    if isinstance(value, (str, int, float, bool)):
      if isinstance(value, str) and len(value) > 120:
        continue
      if len(details) >= 12:
        break
      details[key] = _redact_sensitive_text(value, key) if isinstance(value, str) else value
  return details


def _is_sys_topic(topic: str) -> bool:
  if not SYS_TOPICS_ENABLED:
    return False
  if not MQTT_SYS_TOPIC:
    return False
  if MQTT_SYS_TOPIC.startswith("$SYS"):
    return topic.startswith("$SYS/")
  if MQTT_SYS_TOPIC.endswith("/#"):
    prefix = MQTT_SYS_TOPIC[:-2]
    return topic.startswith(prefix)
  return topic == MQTT_SYS_TOPIC


def _update_node(topic: str, payload_info: Dict[str, Any]) -> NodeState:
  payload_json = payload_info.get("json")
  payload_text = payload_info.get("text", "")
  node_id = _extract_node_id(payload_json, topic) or f"topic:{topic}"
  now = time.time()

  with state_lock:
    node = nodes.get(node_id)
    if node is None:
      node = NodeState(node_id=node_id)
      nodes[node_id] = node
    if not node.first_seen:
      node.first_seen = now
    node.last_seen = now
    # Paho processes observations in receipt order. Move a refresh instead of
    # inserting another expiry entry for every packet from the same observer.
    _activity_index()
    _last_seen[node_id] = now
    _last_seen.move_to_end(node_id)
    _online[node_id] = now
    _online.move_to_end(node_id)
    node.last_topic = topic
    node.message_count += 1
    node.last_payload_preview = _sanitize_text(payload_text)

    if payload_json is not None:
      name = _extract_name(payload_json)
      if name:
        node.name = name
        name_cache[node_id] = name
      if isinstance(payload_json, dict) and _is_device_report(topic, node_id):
        role = _extract_role(payload_json, node_id)
        if role:
          node.reported_role = role
        if any(key in payload_json for key in ("model", "client_version", "firmware_version")):
          node.product_role = _infer_role_from_payload(topic, payload_json)
      details = _extract_details(payload_json)
      if details:
        node.details.update(details)

    if not node.name:
      cached_name = name_cache.get(node_id)
      if cached_name:
        node.name = cached_name
    _refresh_role(node)
    return node


def _update_sys(topic: str, payload_info: Dict[str, Any]) -> Any:
  global last_sys_at
  now = time.time()
  value = payload_info.get("text", "")
  sys_value = _coerce_sys_value(value)
  with state_lock:
    sys_topics[topic] = {"value": sys_value, "ts": now}
    last_sys_at = now
    if SYS_TOPICS_LIMIT and len(sys_topics) > SYS_TOPICS_LIMIT:
      oldest_topic = min(sys_topics.items(), key=lambda item: item[1].get("ts", 0.0))[0]
      sys_topics.pop(oldest_topic, None)
  return sys_value


def _should_ignore_retained_message(topic: str, msg: mqtt.MQTTMessage) -> bool:
  if not getattr(msg, "retain", False):
    return False
  return topic.endswith("/internal")


_indexed_nodes = nodes
_last_seen = OrderedDict()
_online = OrderedDict()


def _activity_index():
  # Only rebuild when the complete state owner is replaced, e.g. on reload.
  global _indexed_nodes
  if _indexed_nodes is not nodes:
    _indexed_nodes = nodes
    _last_seen.clear()
    _online.clear()
    for key, node in sorted(nodes.items(), key=lambda row: row[1].last_seen):
      _last_seen[key] = _online[key] = node.last_seen


def _expire_activity(now):
  removed = []
  with state_lock:
    _activity_index()
    while message_times and message_times[0] < now - STATS_WINDOW_SECONDS:
      message_times.popleft()
    while _online and next(iter(_online.values())) < now - MQTT_ONLINE_SECONDS:
      _online.popitem(last=False)
    if NODE_PURGE_SECONDS > 0:
      while _last_seen and next(iter(_last_seen.values())) < now - NODE_PURGE_SECONDS:
        node_id, _ = _last_seen.popitem(last=False)
        _online.pop(node_id, None)
        nodes.pop(node_id, None)
        removed.append(node_id)
  for node_id in removed:
    _queue_broadcast({"type": "node_remove", "node_id": node_id})


def _record_message() -> None:
  global message_total, last_message_at
  now = time.time()
  with state_lock:
    message_total += 1
    last_message_at = now
    message_times.append(now)
  _expire_activity(now)


def _empty_traffic_counts(keys: tuple) -> Dict[str, int]:
  return {key: 0 for key in keys}


def _resolve_packet_name(node_id: Optional[str], name_hint: Optional[str]) -> Optional[str]:
  if name_hint:
    cleaned = str(name_hint).strip()
    if cleaned:
      return cleaned
  if not node_id:
    return None
  with state_lock:
    node = nodes.get(node_id)
    if node and node.name:
      return node.name
    cached = name_cache.get(node_id)
  return cached or None


def _classify_route_label(value: Any) -> str:
  if value is None:
    return "other"
  route = str(value).strip().upper()
  if route == "F":
    return "flood"
  if route == "D":
    return "direct"
  return "other"


def _classify_payload_label(value: Any) -> str:
  try:
    packet_type = int(str(value).strip())
  except (TypeError, ValueError):
    return "other"
  if packet_type == 4:
    return "advert"
  if packet_type in (8, 9):
    return "trace"
  if packet_type in (2, 5):
    return "message"
  return "other"


def _extract_packet_event(topic: str, payload_info: Dict[str, Any]) -> Optional[Dict[str, Any]]:
  if not topic.endswith("/packets"):
    return None
  payload_json = payload_info.get("json")
  if not isinstance(payload_json, dict):
    return None
  packet_type = payload_json.get("packet_type")
  route_value = payload_json.get("route")
  packet_hash = payload_json.get("hash")
  raw_payload = payload_json.get("raw")
  if packet_type is None and route_value is None and not packet_hash and not raw_payload:
    return None
  dedupe_parts = [
    str(packet_hash or "").strip(),
    str(raw_payload or "").strip(),
    str(packet_type or "").strip(),
    str(route_value or "").strip(),
  ]
  dedupe_key = "|".join(part for part in dedupe_parts if part)
  if not dedupe_key:
    dedupe_key = f"{topic}|{payload_info.get('text', '')}"
  node_id = _extract_node_id(payload_json, topic)
  packet_name = _resolve_packet_name(node_id, _extract_name(payload_json))
  return {
    "ts": time.time(),
    "route": _classify_route_label(route_value),
    "payload": _classify_payload_label(packet_type),
    "dedupe_key": dedupe_key,
    "node_id": node_id,
    "name": packet_name,
    "topic": topic,
  }


def _build_packet_event_from_row(
  topic: str,
  payload_json_text: str,
  ts: float,
  node_id: Optional[str] = None,
  name: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
  if not topic.endswith("/packets"):
    return None
  if not payload_json_text:
    return None
  try:
    payload_json = json.loads(payload_json_text)
  except json.JSONDecodeError:
    return None
  if not isinstance(payload_json, dict):
    return None
  packet_type = payload_json.get("packet_type")
  route_value = payload_json.get("route")
  packet_hash = payload_json.get("hash")
  raw_payload = payload_json.get("raw")
  if packet_type is None and route_value is None and not packet_hash and not raw_payload:
    return None
  dedupe_parts = [
    str(packet_hash or "").strip(),
    str(raw_payload or "").strip(),
    str(packet_type or "").strip(),
    str(route_value or "").strip(),
  ]
  dedupe_key = "|".join(part for part in dedupe_parts if part)
  if not dedupe_key:
    dedupe_key = f"{topic}|{payload_json_text}"
  resolved_node_id = node_id or _extract_node_id(payload_json, topic)
  packet_name = _resolve_packet_name(resolved_node_id, name or _extract_name(payload_json))
  return {
    "ts": float(ts or time.time()),
    "route": _classify_route_label(route_value),
    "payload": _classify_payload_label(packet_type),
    "dedupe_key": dedupe_key,
    "node_id": resolved_node_id,
    "name": packet_name,
    "topic": topic,
  }


class _TrafficEvents(deque):
  """Retention-owned index: updates are amortized O(1), reads O(buckets + talkers).

  Auxiliary queues only hold references to retained events. In particular the
  first nonempty name/topic and stable talker tie order must move on expiry,
  rather than retaining stale metadata from the first packet ever observed.
  All access is protected by state_lock, like the original retained deque.
  """

  def __init__(self, events=()):
    super().__init__()
    self.bucket_seconds = max(1, math.ceil(max(1, TRAFFIC_HISTORY_SECONDS) / TRAFFIC_CHART_BUCKETS))
    self.route_counts = _empty_traffic_counts(TRAFFIC_ROUTE_KEYS)
    self.payload_counts = _empty_traffic_counts(TRAFFIC_PAYLOAD_KEYS)
    self.buckets = {}
    self.talkers = {}
    self.sequence = 0
    self.extend(events)

  @staticmethod
  def _counts(target, event, delta, normalized=False):
    for field, keys in (("route", TRAFFIC_ROUTE_KEYS), ("payload", TRAFFIC_PAYLOAD_KEYS)):
      key = event.get(field, "other")
      if normalized:
        key = str(key or "other")
      counts = target[field + "_counts"]
      counts[key] = counts.get(key, 0) + delta
      if counts[key] == 0 and key not in keys:
        del counts[key]

  def append(self, event):
    super().append(event)
    self.sequence += 1
    item = (self.sequence, event)
    self._counts(self.__dict__, event, 1)
    bucket_key = (int(event["ts"]) // self.bucket_seconds) * self.bucket_seconds
    bucket = self.buckets.get(bucket_key)
    if bucket is None:
      bucket = {
        "total": 0, "route_counts": _empty_traffic_counts(TRAFFIC_ROUTE_KEYS),
        "payload_counts": _empty_traffic_counts(TRAFFIC_PAYLOAD_KEYS),
      }
      self.buckets[bucket_key] = bucket
    bucket["total"] += 1
    self._counts(bucket, event, 1)
    key = str(event.get("node_id") or event.get("topic") or "unknown")
    talker = self.talkers.get(key)
    if talker is None:
      talker = {
        "events": deque(), "names": deque(), "topics": deque(), "latest": deque(),
        "route_counts": _empty_traffic_counts(TRAFFIC_ROUTE_KEYS),
        "payload_counts": _empty_traffic_counts(TRAFFIC_PAYLOAD_KEYS),
      }
      self.talkers[key] = talker
    talker["events"].append(item)
    if event.get("name"):
      talker["names"].append(item)
    if event.get("topic"):
      talker["topics"].append(item)
    while talker["latest"] and talker["latest"][-1][1]["ts"] <= event["ts"]:
      talker["latest"].pop()
    talker["latest"].append(item)
    self._counts(talker, event, 1, normalized=True)

  def extend(self, events):
    for event in events:
      self.append(event)

  def popleft(self):
    event = super().popleft()
    self._counts(self.__dict__, event, -1)
    bucket_key = (int(event["ts"]) // self.bucket_seconds) * self.bucket_seconds
    bucket = self.buckets[bucket_key]
    bucket["total"] -= 1
    self._counts(bucket, event, -1)
    if not bucket["total"]:
      del self.buckets[bucket_key]
    key = str(event.get("node_id") or event.get("topic") or "unknown")
    talker = self.talkers[key]
    sequence, _ = talker["events"].popleft()
    for field in ("names", "topics", "latest"):
      if talker[field] and talker[field][0][0] == sequence:
        talker[field].popleft()
    self._counts(talker, event, -1, normalized=True)
    if not talker["events"]:
      del self.talkers[key]
    return event

  def clear(self):
    self.__init__()

  def top_talkers(self, packets_total):
    ordered = heapq.nsmallest(TRAFFIC_TOP_TALKERS_LIMIT, self.talkers.values(), key=lambda item: (
      -len(item["events"]), -max(0.0, item["latest"][0][1]["ts"]), item["events"][0][0],
    ))
    result = []
    for item in ordered:
      first = item["events"][0][1]
      entry = {
        "node_id": first.get("node_id"),
        "name": item["names"][0][1].get("name") if item["names"] else first.get("name"),
        "topic": str(item["topics"][0][1].get("topic")) if item["topics"] else "",
        "packets": len(item["events"]),
        "last_seen": max(0.0, item["latest"][0][1]["ts"]),
        "route_counts": dict(item["route_counts"]),
        "payload_counts": dict(item["payload_counts"]),
      }
      entry["share"] = round(entry["packets"] / packets_total * 100, 1) if packets_total else 0.0
      entry["route_lead"] = _dominant_traffic_key(entry["route_counts"], TRAFFIC_ROUTE_KEYS)
      entry["payload_lead"] = _dominant_traffic_key(entry["payload_counts"], TRAFFIC_PAYLOAD_KEYS)
      result.append(entry)
    return result


def _ensure_traffic_index() -> None:
  global traffic_events
  bucket_seconds = max(1, math.ceil(max(1, TRAFFIC_HISTORY_SECONDS) / TRAFFIC_CHART_BUCKETS))
  # Fixtures/embedders can replace the deque; never reuse an index for old state.
  if not isinstance(traffic_events, _TrafficEvents) or traffic_events.bucket_seconds != bucket_seconds:
    traffic_events = _TrafficEvents(traffic_events)


def _prune_traffic_state(now: float) -> None:
  _ensure_traffic_index()
  cutoff = now - TRAFFIC_HISTORY_SECONDS
  while traffic_events and traffic_events[0]["ts"] < cutoff:
    traffic_events.popleft()
  while traffic_identity_queue and traffic_identity_queue[0][1] < cutoff:
    dedupe_key, seen_at = traffic_identity_queue.popleft()
    if traffic_identity_seen.get(dedupe_key) == seen_at:
      traffic_identity_seen.pop(dedupe_key, None)


def _reset_traffic_state() -> None:
  global traffic_events, traffic_packets_total, last_traffic_packet_at
  traffic_events = _TrafficEvents()
  traffic_identity_queue.clear()
  traffic_identity_seen.clear()
  traffic_packets_total = 0
  last_traffic_packet_at = 0.0


def _append_loaded_traffic_event(
  ts: float,
  route: str,
  payload: str,
  dedupe_key: str,
  node_id: Optional[str] = None,
  name: Optional[str] = None,
  topic: Optional[str] = None,
) -> None:
  global traffic_packets_total, last_traffic_packet_at
  traffic_packets_total += 1
  if ts > last_traffic_packet_at:
    last_traffic_packet_at = ts
  history_cutoff = time.time() - TRAFFIC_HISTORY_SECONDS
  if ts < history_cutoff:
    return
  traffic_events.append(
    {
      "ts": ts,
      "route": route,
      "payload": payload,
      "node_id": node_id,
      "name": name,
      "topic": topic or "",
    }
  )
  traffic_identity_queue.append((dedupe_key, ts))
  traffic_identity_seen[dedupe_key] = ts


def _persist_traffic_event(packet_event: Dict[str, Any]) -> None:
  global last_packet_purge
  if packet_db is None or PACKET_RETENTION_SECONDS <= 0:
    return
  values = (
    float(packet_event.get("ts") or time.time()),
    packet_event.get("dedupe_key", ""),
    packet_event.get("route", "other"),
    packet_event.get("payload", "other"),
    packet_event.get("node_id"),
    packet_event.get("name"),
    packet_event.get("topic", ""),
  )
  writer = _writer
  if writer is not None:
    writer.submit(packet_writer.TRAFFIC, values)
    return
  with packet_db_lock:
    last_packet_purge = packet_writer.write_sync(
      packet_db, (packet_writer.TRAFFIC, values), PACKET_RETENTION_SECONDS,
      BATTERYINFO_RETENTION_SECONDS, last_packet_purge,
    )


def _backfill_traffic_events_from_packets() -> None:
  if packet_db is None or PACKET_RETENTION_SECONDS <= 0:
    return
  with packet_db_lock:
    rows = packet_db.execute(
      """
      SELECT ts, topic, node_id, name, payload_json
      FROM packets
      WHERE topic LIKE '%/packets' AND payload_json IS NOT NULL AND payload_json != ''
      ORDER BY ts ASC
      """
    ).fetchall()
  if not rows:
    return

  seen_recent: Dict[str, float] = {}
  recent_queue = deque()
  inserts = []
  for ts, topic, node_id, name, payload_json_text in rows:
    packet_event = _build_packet_event_from_row(topic, payload_json_text, ts, node_id, name)
    if not packet_event:
      continue
    event_ts = float(packet_event["ts"])
    cutoff = event_ts - TRAFFIC_HISTORY_SECONDS
    while recent_queue and recent_queue[0][1] < cutoff:
      old_key, old_ts = recent_queue.popleft()
      if seen_recent.get(old_key) == old_ts:
        seen_recent.pop(old_key, None)
    dedupe_key = packet_event["dedupe_key"]
    if dedupe_key in seen_recent:
      continue
    seen_recent[dedupe_key] = event_ts
    recent_queue.append((dedupe_key, event_ts))
    inserts.append(
      (
        event_ts,
        dedupe_key,
        packet_event["route"],
        packet_event["payload"],
        packet_event.get("node_id"),
        packet_event.get("name"),
        packet_event.get("topic", topic),
      )
    )

  if not inserts:
    return

  with packet_db_lock:
    packet_db.executemany(
      """
      INSERT INTO traffic_events (ts, dedupe_key, route_class, payload_class, node_id, name, topic)
      VALUES (?, ?, ?, ?, ?, ?, ?)
      """,
      inserts,
    )
    packet_db.commit()


def _load_traffic_events() -> None:
  with state_lock:
    _reset_traffic_state()
  if packet_db is None or PACKET_RETENTION_SECONDS <= 0:
    return

  with packet_db_lock:
    traffic_count = packet_db.execute(
      "SELECT COUNT(*) FROM traffic_events"
    ).fetchone()[0]
    enriched_count = packet_db.execute(
      """
      SELECT COUNT(*)
      FROM traffic_events
      WHERE node_id IS NOT NULL OR name IS NOT NULL OR (topic IS NOT NULL AND topic != '')
      """
    ).fetchone()[0]
    packet_count = packet_db.execute(
      "SELECT COUNT(*) FROM packets WHERE topic LIKE '%/packets'"
    ).fetchone()[0]
  if traffic_count == 0:
    _backfill_traffic_events_from_packets()
  elif enriched_count < traffic_count and packet_count > 0:
    with packet_db_lock:
      packet_db.execute("DELETE FROM traffic_events")
      packet_db.commit()
    _backfill_traffic_events_from_packets()

  with packet_db_lock:
    rows = packet_db.execute(
      """
      SELECT ts, dedupe_key, route_class, payload_class, node_id, name, topic
      FROM traffic_events
      ORDER BY ts ASC
      """
    ).fetchall()

  with state_lock:
    _reset_traffic_state()
    for ts, dedupe_key, route_class, payload_class, node_id, name, topic in rows:
      _append_loaded_traffic_event(
        float(ts or 0.0),
        str(route_class or "other"),
        str(payload_class or "other"),
        str(dedupe_key or ""),
        str(node_id) if node_id else None,
        str(name) if name else None,
        str(topic) if topic else "",
      )
    _prune_traffic_state(time.time())


def _record_traffic_event(packet_event: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
  global traffic_packets_total, last_traffic_packet_at
  if not packet_event:
    return None
  now = float(packet_event.get("ts") or time.time())
  dedupe_key = packet_event.get("dedupe_key")
  if not dedupe_key:
    return None
  with state_lock:
    _prune_traffic_state(now)
    if dedupe_key in traffic_identity_seen:
      return None
    traffic_identity_seen[dedupe_key] = now
    traffic_identity_queue.append((dedupe_key, now))
    traffic_events.append(
      {
        "ts": now,
        "route": packet_event.get("route", "other"),
        "payload": packet_event.get("payload", "other"),
        "node_id": packet_event.get("node_id"),
        "name": packet_event.get("name"),
        "topic": packet_event.get("topic", ""),
      }
    )
    traffic_packets_total += 1
    last_traffic_packet_at = now
  _persist_traffic_event(packet_event)
  return {
    "ts": now,
    "route": packet_event.get("route", "other"),
    "payload": packet_event.get("payload", "other"),
    "node_id": packet_event.get("node_id"),
    "name": packet_event.get("name"),
    "topic": packet_event.get("topic", ""),
  }


def _dominant_traffic_key(counts: Dict[str, int], keys: tuple) -> str:
  best_key = keys[0]
  best_value = -1
  for key in keys:
    value = int(counts.get(key, 0))
    if value > best_value:
      best_key = key
      best_value = value
  return best_key


def _build_top_talkers(events: list, packets_total: int) -> list:
  talkers: Dict[str, Dict[str, Any]] = {}
  for event in events:
    node_id = event.get("node_id")
    topic = str(event.get("topic") or "")
    talker_key = str(node_id or topic or "unknown")
    entry = talkers.get(talker_key)
    if entry is None:
      entry = {
        "node_id": node_id,
        "name": event.get("name"),
        "topic": topic,
        "packets": 0,
        "last_seen": 0.0,
        "route_counts": _empty_traffic_counts(TRAFFIC_ROUTE_KEYS),
        "payload_counts": _empty_traffic_counts(TRAFFIC_PAYLOAD_KEYS),
      }
      talkers[talker_key] = entry
    entry["packets"] += 1
    entry["last_seen"] = max(float(entry["last_seen"]), float(event.get("ts") or 0.0))
    route_key = str(event.get("route") or "other")
    payload_key = str(event.get("payload") or "other")
    entry["route_counts"][route_key] = entry["route_counts"].get(route_key, 0) + 1
    entry["payload_counts"][payload_key] = entry["payload_counts"].get(payload_key, 0) + 1
    if not entry.get("name") and event.get("name"):
      entry["name"] = event.get("name")
    if not entry.get("topic") and topic:
      entry["topic"] = topic

  top_talkers = sorted(
    talkers.values(),
    key=lambda item: (-int(item["packets"]), -float(item["last_seen"])),
  )[:TRAFFIC_TOP_TALKERS_LIMIT]
  for item in top_talkers:
    item["share"] = round((item["packets"] / packets_total) * 100, 1) if packets_total else 0.0
    item["route_lead"] = _dominant_traffic_key(item["route_counts"], TRAFFIC_ROUTE_KEYS)
    item["payload_lead"] = _dominant_traffic_key(item["payload_counts"], TRAFFIC_PAYLOAD_KEYS)
  return top_talkers


def _build_bursts(history: list) -> list:
  bursts = []
  for bucket in history:
    total = int(bucket.get("total", 0))
    if total <= 0:
      continue
    route_counts = bucket.get("route_counts") or _empty_traffic_counts(TRAFFIC_ROUTE_KEYS)
    payload_counts = bucket.get("payload_counts") or _empty_traffic_counts(TRAFFIC_PAYLOAD_KEYS)
    route_lead = _dominant_traffic_key(route_counts, TRAFFIC_ROUTE_KEYS)
    payload_lead = _dominant_traffic_key(payload_counts, TRAFFIC_PAYLOAD_KEYS)
    bursts.append(
      {
        "ts": bucket["ts"],
        "bucket_seconds": bucket["bucket_seconds"],
        "total": total,
        "route_lead": route_lead,
        "route_lead_share": round((route_counts.get(route_lead, 0) / total) * 100, 1),
        "payload_lead": payload_lead,
        "payload_lead_share": round((payload_counts.get(payload_lead, 0) / total) * 100, 1),
      }
    )
  bursts.sort(key=lambda item: (-int(item["total"]), -float(item["ts"])))
  return bursts[:TRAFFIC_BURST_LIMIT]


def _build_traffic(now: float, include_history: bool = True) -> Dict[str, Any]:
  with state_lock:
    _prune_traffic_state(now)
    assert isinstance(traffic_events, _TrafficEvents)
    packets_total = traffic_packets_total
    last_packet_at = last_traffic_packet_at
    route_counts = dict(traffic_events.route_counts)
    payload_counts = dict(traffic_events.payload_counts)
    packet_rate_count = len(traffic_events)
    top_talkers = traffic_events.top_talkers(packets_total)
    buckets = {
      key: {"total": value["total"], "route_counts": dict(value["route_counts"]),
            "payload_counts": dict(value["payload_counts"])}
      for key, value in traffic_events.buckets.items()
    }

  summary_window_seconds = max(1, TRAFFIC_HISTORY_SECONDS)

  scale = 1.0 / summary_window_seconds

  traffic = {
    "window_seconds": summary_window_seconds,
    "history_seconds": TRAFFIC_HISTORY_SECONDS,
    "unique_packets_total": packets_total,
    "packets_per_second": round(packet_rate_count * scale, 2),
    "last_packet_at": last_packet_at,
    "route_counts": route_counts,
    "route_rates": {
      key: round(route_counts[key] * scale, 2)
      for key in TRAFFIC_ROUTE_KEYS
    },
    "payload_counts": payload_counts,
    "payload_rates": {
      key: round(payload_counts[key] * scale, 2)
      for key in TRAFFIC_PAYLOAD_KEYS
    },
  }

  history_seconds = max(1, TRAFFIC_HISTORY_SECONDS)
  bucket_seconds = max(1, math.ceil(history_seconds / TRAFFIC_CHART_BUCKETS))
  bucket_count = max(1, math.ceil(history_seconds / bucket_seconds))
  # Align the right edge with the current partial bucket. When the window
  # straddles two populated partial bins, retain the leading one as well.
  end_bucket = (int(now) // bucket_seconds) * bucket_seconds
  bucket_start = end_bucket - (bucket_count - 1) * bucket_seconds
  if bucket_start - bucket_seconds in buckets:
    bucket_start -= bucket_seconds
    bucket_count += 1
  history = []
  for index in range(bucket_count):
    ts_value = bucket_start + (index * bucket_seconds)
    bucket = {
      "ts": ts_value,
      "bucket_seconds": bucket_seconds,
      "total": 0,
      "route_counts": _empty_traffic_counts(TRAFFIC_ROUTE_KEYS),
      "payload_counts": _empty_traffic_counts(TRAFFIC_PAYLOAD_KEYS),
    }
    history.append(bucket)

  for bucket in history:
    counts = buckets.get(bucket["ts"])
    if counts is not None:
      bucket.update(counts)

  traffic["top_talkers"] = top_talkers
  traffic["bursts"] = _build_bursts(history)

  if not include_history:
    traffic["bucket_seconds"] = bucket_seconds
    return traffic

  traffic["bucket_seconds"] = bucket_seconds
  traffic["history"] = history
  return traffic


_DECODER_BATCH_SIZE = 128
_DECODER_QUEUE_SIZE = 512
_DECODER_TIMEOUT = 3.0
_BatteryRow = tuple[float, str, Optional[str], Optional[str], str]


class _BatteryDecoder:
  """One local Node child. Startup decodes synchronously, MQTT feeds the FIFO."""

  def __init__(self, channel_key: str):
    self.channel_key = channel_key
    self.child = None
    self.io_lock = threading.Lock()
    self.pending = deque()
    self.condition = threading.Condition()
    self.stopping = False
    self.closing = False
    self.failed = False
    self.retrying = False
    self.failures = 0
    self.thread = threading.Thread(target=self._run, name="battery-decoder", daemon=True)

  def submit(self, row: _BatteryRow) -> None:
    # One final in-flight Paho callback can submit while the network stops.
    with self.condition:
      self.condition.wait_for(lambda: self.stopping or self.closing or len(self.pending) < _DECODER_QUEUE_SIZE)
      if self.stopping or (self.closing and len(self.pending) >= _DECODER_QUEUE_SIZE + 1):
        raise RuntimeError("Battery decoder is stopping")
      self.pending.append(row)
      self.condition.notify_all()

  def _run(self) -> None:
    while True:
      with self.condition:
        self.condition.wait_for(lambda: self.pending or self.stopping)
        if not self.pending:
          return
        rows = [self.pending.popleft() for _ in range(min(len(self.pending), _DECODER_BATCH_SIZE))]
        self.condition.notify_all()
      # Keep the in-flight batch until the transaction succeeds. The unique
      # index makes replay safe, including a failure after an uncertain commit.
      delay = 0.05
      while True:
        try:
          _process_batteryinfo_batch(rows, self.channel_key)
          self.retrying = False
          break
        except Exception as exc:
          if not self.retrying:
            print(f"[mqtt-dashboard] retrying battery batch: {type(exc).__name__}", flush=True)
          self.retrying = True
          self.failures += 1
          time.sleep(delay)
          delay = min(1.0, delay * 2)

  def close_child(self, *, abort: bool = False) -> None:
    child = self.child
    if child is None:
      return
    assert child.stdin is not None and child.stdout is not None
    child.stdin.close()
    if abort:
      child.kill()
    try:
      child.wait(timeout=0.5)
    except subprocess.TimeoutExpired:
      child.kill()
      child.wait()
    finally:
      child.stdout.close()
      self.child = None

  def _exchange(self, request: bytes) -> bytearray:
    import selectors

    if self.child is None:
      self.child = subprocess.Popen(
        ["node", BATTERYINFO_DECODER_PATH, "--worker"], cwd=ROOT_DIR,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0,
        env={k: os.environ[k] for k in ("PATH", "NODE_PATH") if k in os.environ},
      )
      assert self.child.stdin is not None and self.child.stdout is not None
      os.set_blocking(self.child.stdin.fileno(), False)
      os.set_blocking(self.child.stdout.fileno(), False)
    # A stalled child can block either side of the pipe. One absolute deadline
    # covers the complete write AND read, including partial frames.
    child = self.child
    assert child.stdin is not None and child.stdout is not None
    deadline = time.monotonic() + _DECODER_TIMEOUT
    data = memoryview(request)
    response = bytearray()
    with selectors.DefaultSelector() as selector:
      selector.register(child.stdin, selectors.EVENT_WRITE)
      while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not selector.select(remaining):
          raise TimeoutError
        if data:
          data = data[os.write(child.stdin.fileno(), data):]
          if not data:
            selector.unregister(child.stdin)
            selector.register(child.stdout, selectors.EVENT_READ)
          continue
        part = os.read(child.stdout.fileno(), 65536)
        if not part or len(response) + len(part) > 2 * 1024 * 1024:
          raise ValueError("Invalid decoder frame")
        response.extend(part)
        if response.endswith(b"\n"):
          return response

  def request(self, raw_hexes: list[str], channel_key: str) -> tuple[dict, str]:
    frame = (json.dumps({"channelKey": channel_key, "rawHexes": raw_hexes}) + "\n").encode()
    with self.io_lock:
      # The child does no writes to storage. Retry the same batch once on a
      # fresh pipe, never allowing a late response to answer a later request.
      for _ in range(2):
        try:
          results = _decoder_results(json.loads(self._exchange(frame)), set(raw_hexes))
          self.failed = False
          return results, ""
        except (OSError, ValueError, RecursionError) as exc:
          self.failed = True
          self.close_child(abort=True)
          if isinstance(exc, FileNotFoundError):
            return {}, "decoder_unavailable"
      return {}, "decoder_failed"


def _decoder_results(payload: Any, requested: set[str]) -> dict:
  if not isinstance(payload, dict) or not isinstance(payload.get("results"), dict):
    raise ValueError("Invalid decoder response")
  for raw, item in payload["results"].items():
    if (raw not in requested or not isinstance(item, dict)
        or not isinstance(item.get("text"), str) or not item["text"].strip()
        or type(item.get("sender_timestamp")) is not int or not 0 <= item["sender_timestamp"] <= 0xFFFFFFFF
        or type(item.get("flags")) is not int or not 0 <= item["flags"] <= 255):
      raise ValueError("Invalid decoder result")
    item["text"].encode("utf-8")  # Reject unpaired surrogates before SQLite.
  return payload["results"]


_decoder: Optional[_BatteryDecoder] = None


def _start_decoder() -> None:
  global _decoder
  if _decoder is not None or not BATTERYINFO_ENABLED or packet_db is None:
    return
  key = _parse_channel_secret(BATTERYINFO_CHANNEL_KEY)
  if key is None:
    return
  decoder = _BatteryDecoder(key)
  try:
    decoder.request([], key)
    decoder.thread.start()
  except BaseException:
    decoder.close_child(abort=True)
    raise
  _decoder = decoder


def _stop_decoder() -> None:
  global _decoder
  decoder = _decoder
  if decoder is None:
    return
  with decoder.condition:
    decoder.stopping = True
    decoder.condition.notify_all()
  decoder.thread.join(timeout=20)
  if decoder.thread.is_alive():
    raise TimeoutError("Battery queue still draining; keep SQLite open")
  with decoder.io_lock:
    decoder.close_child()
  _decoder = None


def _decoder_health() -> Dict[str, Any]:
  decoder = _decoder
  if decoder is None:
    return {"healthy": not BATTERYINFO_ENABLED, "pending": 0}
  child = decoder.child
  return {
    "failures": decoder.failures,
    "healthy": (not decoder.failed and not decoder.retrying and decoder.thread.is_alive()
                and child is not None and child.poll() is None),
    "pending": len(decoder.pending),
  }


def _batteryinfo_raw(value: Any) -> str:
  # Keep even malformed MQTT values out of the queue and private pipe.
  if not isinstance(value, str) or len(value) > 2048:
    return ""
  raw = value.strip()
  if len(raw) < 6 or len(raw) % 2 or not re.fullmatch(r"[0-9a-fA-F]+", raw):
    return ""
  return raw.upper()


def _decode_group_text_payloads(
  raw_hex_values: list[str],
  channel_key: str,
) -> tuple[Dict[str, Dict[str, Any]], str]:
  normalized = list(dict.fromkeys(raw for value in raw_hex_values if (raw := _batteryinfo_raw(value))))
  if not normalized:
    return {}, ""
  # Non-lifespan callers own a short-lived decoder and must reap it too.
  active = _decoder
  decoder = active or _BatteryDecoder(channel_key)
  decoded_by_raw = {}
  try:
    for index in range(0, len(normalized), _DECODER_BATCH_SIZE):
      chunk = normalized[index:index + _DECODER_BATCH_SIZE]
      results, error = decoder.request(chunk, channel_key)
      if error:
        return {}, error
      decoded_by_raw.update(results)
    return decoded_by_raw, ""
  finally:
    if active is None:
      decoder.close_child()


def _parse_optional_metric(match: Optional[re.Match]) -> Optional[float]:
  if not match:
    return None
  raw_value = str(match.group("value") or "").strip().lower()
  if raw_value == "na":
    return None
  try:
    value = float(raw_value)
    return value if math.isfinite(value) else None
  except ValueError:
    return None


def _parse_batteryinfo_message(text: str) -> Optional[Dict[str, Any]]:
  text = (text or "").strip()
  if not text:
    return None
  prefix = ""
  body = text
  if ":" in text:
    prefix, body = text.split(":", 1)
    prefix = prefix.strip()
    body = body.strip()
  battery_match = BATTERYINFO_BATTERY_PATTERN.search(body)
  if not battery_match or not math.isfinite(volts := float(battery_match.group("volts"))):
    return None
  return {
    "sender_name": prefix or None,
    "message_body": body,
    "battery_v": volts,
    "battery_percent": int(battery_match.group("percent")),
    "temp_c": _parse_optional_metric(BATTERYINFO_TEMP_PATTERN.search(body)),
    "humidity_percent": _parse_optional_metric(BATTERYINFO_HUM_PATTERN.search(body)),
    "pressure_hpa": _parse_optional_metric(BATTERYINFO_PRESS_PATTERN.search(body)),
    "altitude_m": _parse_optional_metric(BATTERYINFO_ALT_PATTERN.search(body)),
  }


def _batteryinfo_key_fingerprint(channel_key: str) -> str:
  return hashlib.sha256(channel_key.encode("ascii", "ignore")).hexdigest()


def _batteryinfo_row(ts, topic, node_id, name, payload) -> Optional[_BatteryRow]:
  if not isinstance(ts, (int, float)) or not math.isfinite(ts):
    return None
  if isinstance(payload, (str, bytes)):
    try:
      payload = json.loads(payload)
    except (ValueError, RecursionError):
      return None
  if not isinstance(payload, dict):
    return None
  packet_type = payload.get("packet_type")
  if packet_type != 5 and not (isinstance(packet_type, str) and packet_type.strip() == "5"):
    return None
  raw = _batteryinfo_raw(payload.get("raw"))
  return (ts, topic, node_id, name, raw) if raw else None


def _decode_batteryinfo_entries(
  rows: list[_BatteryRow], channel_key: str,
) -> tuple[list[Dict[str, Any]], str]:
  decoded_packets, decoder_error = _decode_group_text_payloads([row[4] for row in rows], channel_key)
  if decoder_error:
    return [], decoder_error

  entries = []
  seen: Set[str] = set()
  for ts, topic, node_id, packet_name, raw_hex in rows:
    # JSON permits unpaired surrogate escapes, but SQLite binds UTF-8 text.
    topic, node_id, packet_name = (packet_writer.sqlite_text(value)
                                   for value in (topic, node_id, packet_name))
    decoded = decoded_packets.get(raw_hex)
    if not decoded:
      continue
    parsed = _parse_batteryinfo_message(decoded["text"])
    if not parsed:
      continue
    dedupe_key = f"{decoded['sender_timestamp']}|{parsed['message_body']}"
    if dedupe_key in seen:
      continue
    seen.add(dedupe_key)
    sender_name = parsed["sender_name"] or packet_name or node_id or "Unknown"
    entries.append(
      {
        "ts": float(ts),
        "dedupe_key": dedupe_key,
        "sender_timestamp": int(decoded["sender_timestamp"]),
        "node_id": node_id,
        "packet_name": packet_name,
        "sender_name": sender_name,
        "topic": topic,
        "text": decoded["text"],
        "message_body": parsed["message_body"],
        "battery_v": parsed["battery_v"],
        "battery_percent": parsed["battery_percent"],
        "temp_c": parsed["temp_c"],
        "humidity_percent": parsed["humidity_percent"],
        "pressure_hpa": parsed["pressure_hpa"],
        "altitude_m": parsed["altitude_m"],
      }
    )
  return entries, ""


def _persist_batteryinfo_entries(
  entries: list[Dict[str, Any]], key_fingerprint: str, *, replace_stale: bool = False,
) -> bool:
  if packet_db is None or not entries:
    return False
  with packet_db_lock, packet_db:
    if replace_stale:
      packet_db.execute("DELETE FROM batteryinfo_events WHERE key_fingerprint <> ?", (key_fingerprint,))
    cursor = packet_db.executemany(
      """
      INSERT OR IGNORE INTO batteryinfo_events (
        ts, dedupe_key, sender_timestamp, node_id, packet_name, sender_name,
        topic, text, message_body, battery_v, battery_percent, temp_c,
        humidity_percent, pressure_hpa, altitude_m, key_fingerprint
      )
      VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
      """,
      [
        (
          entry["ts"],
          entry["dedupe_key"],
          entry["sender_timestamp"],
          entry.get("node_id"),
          entry.get("packet_name"),
          entry["sender_name"],
          entry["topic"],
          entry["text"],
          entry["message_body"],
          entry["battery_v"],
          entry["battery_percent"],
          entry.get("temp_c"),
          entry.get("humidity_percent"),
          entry.get("pressure_hpa"),
          entry.get("altitude_m"),
          key_fingerprint,
        )
        for entry in entries
      ],
    )
  return cursor.rowcount > 0


def _backfill_batteryinfo_events_from_packets(channel_key: str) -> str:
  if packet_db is None:
    return ""
  cutoff = time.time() - max(0, BATTERYINFO_RETENTION_SECONDS)
  fingerprint = _batteryinfo_key_fingerprint(channel_key)
  with packet_db_lock:
    replacing = packet_db.execute(
      "SELECT 1 FROM batteryinfo_events WHERE key_fingerprint <> ? LIMIT 1", (fingerprint,)
    ).fetchone() is not None
    cursor = packet_db.execute(
      """
      SELECT ts, topic, node_id, name, payload_json
      FROM packets
      WHERE ts >= ?
        AND topic LIKE '%/packets'
        AND CASE WHEN json_valid(payload_json)
                 THEN json_extract(payload_json, '$.packet_type') IN ('5', 5) END
      ORDER BY ts ASC, id ASC
      """,
      (cutoff,),
    )
  # Stream retained candidates without holding the DB lock during Node I/O.
  # Only key rotation needs staging: replace old reports atomically on success.
  staged = []
  try:
    while True:
      with packet_db_lock:
        rows = cursor.fetchmany(500)
      if not rows:
        break
      candidates = [row for values in rows if (row := _batteryinfo_row(*values))]
      entries, decoder_error = _decode_batteryinfo_entries(candidates, channel_key)
      if decoder_error:
        return decoder_error
      if replacing:
        staged.extend(entries)
      else:
        _persist_batteryinfo_entries(entries, fingerprint)
  finally:
    with packet_db_lock:
      cursor.close()
  if replacing:
    _persist_batteryinfo_entries(staged, fingerprint, replace_stale=True)
  return ""


def _load_batteryinfo_events() -> None:
  if packet_db is None:
    return
  if not BATTERYINFO_ENABLED:
    return
  channel_key = _parse_channel_secret(BATTERYINFO_CHANNEL_KEY)
  if channel_key is None:
    return
  # Existing reports do not imply complete coverage (disabled intervals,
  # decoder outages, or older versions missing the writer's JSON format).
  error = _backfill_batteryinfo_events_from_packets(channel_key)
  if error:
    print(f"[mqtt-dashboard] batteryinfo backfill failed: {error}")


def _process_batteryinfo_batch(rows: list[_BatteryRow], channel_key: str) -> None:
  entries, decoder_error = _decode_batteryinfo_entries(rows, channel_key)
  if decoder_error:
    raise RuntimeError("Battery decoder did not complete the batch")
  if _persist_batteryinfo_entries(entries, _batteryinfo_key_fingerprint(channel_key)):
    _queue_broadcast({"type": "battery_update"})


def _record_batteryinfo_event(
  topic: str,
  payload_info: Dict[str, Any],
  node: NodeState,
  ts: float,
) -> None:
  if packet_db is None:
    return
  if not BATTERYINFO_ENABLED:
    return
  channel_key = _parse_channel_secret(BATTERYINFO_CHANNEL_KEY)
  if channel_key is None:
    return
  payload = payload_info.get("json")
  if not isinstance(payload, dict):
    return
  row = _batteryinfo_row(ts, topic, node.node_id, node.name, payload)
  if row is None:
    return
  decoder = _decoder
  if decoder is None:
    _process_batteryinfo_batch([row], channel_key)
  else:
    decoder.submit(row)


def _fetch_batteryinfo(now: Optional[float] = None) -> Dict[str, Any]:
  if packet_db is None:
    return {
      "enabled": False,
      "reason": "packet_db_disabled",
      "retention_seconds": BATTERYINFO_RETENTION_SECONDS,
      "entries": [],
      "nodes": [],
      "metrics": [],
      "stats": {"reports": 0, "nodes": 0, "latest_report_at": 0.0},
    }
  secret = _parse_channel_secret(BATTERYINFO_CHANNEL_KEY)
  if secret is None:
    return {
      "enabled": False,
      "reason": "missing_channel_key",
      "retention_seconds": BATTERYINFO_RETENTION_SECONDS,
      "entries": [],
      "nodes": [],
      "metrics": [],
      "stats": {"reports": 0, "nodes": 0, "latest_report_at": 0.0},
    }

  now = float(now or time.time())
  cutoff = now - max(0, BATTERYINFO_RETENTION_SECONDS)
  with packet_db_lock:
    rows = packet_db.execute(
      """
      SELECT
        ts,
        sender_timestamp,
        node_id,
        packet_name,
        sender_name,
        topic,
        text,
        message_body,
        battery_v,
        battery_percent,
        temp_c,
        humidity_percent,
        pressure_hpa,
        altitude_m
      FROM batteryinfo_events
      WHERE ts >= ? AND key_fingerprint = ?
      ORDER BY ts ASC
      """,
      (cutoff, _batteryinfo_key_fingerprint(secret)),
    ).fetchall()

  entries = []
  metrics_present = set()
  latest_by_node: Dict[str, Dict[str, Any]] = {}
  for (
    ts,
    sender_timestamp,
    node_id,
    packet_name,
    sender_name,
    topic,
    text,
    message_body,
    battery_v,
    battery_percent,
    temp_c,
    humidity_percent,
    pressure_hpa,
    altitude_m,
  ) in rows:
    entry = {
      "ts": float(ts),
      "sender_timestamp": int(sender_timestamp or 0),
      "node_id": node_id,
      "packet_name": packet_name,
      "sender_name": sender_name or packet_name or node_id or "Unknown",
      "topic": topic,
      "text": text,
      "message_body": message_body,
      "battery_v": float(battery_v),
      "battery_percent": int(battery_percent),
      "temp_c": temp_c,
      "humidity_percent": humidity_percent,
      "pressure_hpa": pressure_hpa,
      "altitude_m": altitude_m,
    }
    entries.append(entry)
    for metric_key in (
      "battery_v",
      "battery_percent",
      "temp_c",
      "humidity_percent",
      "pressure_hpa",
      "altitude_m",
    ):
      if entry.get(metric_key) is not None:
        metrics_present.add(metric_key)
    if sender_name not in latest_by_node or entry["ts"] >= latest_by_node[sender_name]["ts"]:
      latest_by_node[sender_name] = entry

  entries.sort(key=lambda item: item["ts"])
  nodes = sorted(
    latest_by_node.values(),
    key=lambda item: (-item["ts"], item["sender_name"].lower()),
  )

  latest_report = nodes[0] if nodes else None
  stats = {
    "reports": len(entries),
    "nodes": len(nodes),
    "latest_report_at": latest_report["ts"] if latest_report else 0.0,
    "latest_battery_v": latest_report["battery_v"] if latest_report else None,
    "latest_battery_percent": latest_report["battery_percent"] if latest_report else None,
  }

  return {
    "enabled": True,
    "reason": "",
    "retention_seconds": BATTERYINFO_RETENTION_SECONDS,
    "entries": entries,
    "nodes": nodes,
    "metrics": sorted(metrics_present),
    "stats": stats,
  }


def _build_stats(now: float) -> Dict[str, Any]:
  _expire_activity(now)
  with state_lock:
    online_count = len(_online)
    messages_per_min = 0.0
    if STATS_WINDOW_SECONDS > 0:
      messages_per_min = len(message_times) * (60.0 / STATS_WINDOW_SECONDS)
    return {
      "nodes_total": len(nodes),
      "nodes_online": online_count,
      "messages_total": message_total,
      "messages_per_min": round(messages_per_min, 2),
      "last_message_at": last_message_at,
      "sys_topics": len(sys_topics),
      "last_sys_at": last_sys_at,
    }


def _build_snapshot(include_traffic: bool = True) -> Dict[str, Any]:
  now = time.time()
  stats = _build_stats(now)
  with state_lock:
    nodes_list = [node.to_dict(now) for node in nodes.values()]
    sys_copy = dict(sys_topics)
    broker_copy = dict(broker_state)
  snapshot = {
    "broker": broker_copy,
    "nodes": nodes_list,
    "sys_topics": sys_copy,
    "stats": stats,
    "neighbors": _build_neighbors_topology(),
  }
  if include_traffic:
    snapshot["traffic"] = _build_traffic(now)
  return snapshot


def _queue_broadcast(message: Dict[str, Any]) -> None:
  delivery.publish(message)


def _has_ws_clients() -> bool:
  return delivery.interested()


def _notify_topology(observer_id):
  if delivery.interested(legacy=True):
    _queue_broadcast({"type": "neighbors_update", "neighbors": _build_neighbors_topology()})
  if delivery.interested("neighbors_delta"):
    with state_lock:
      row = neighbor_snapshots.get(observer_id)
      touched = {observer_id}
      if row:
        touched.update(n["pubkey"] for n in row["neighbors"])
      names = {key: name_cache[key] for key in touched if key in name_cache}
    _queue_broadcast({"type": "neighbors_delta", "names": names,
                      "upsert": [row] if row else [], "removed": [] if row else [observer_id]})


def _ensure_neighbor_snapshots_table() -> None:
  if packet_db is None:
    return
  with packet_db_lock:
    packet_db.execute(
      """
      CREATE TABLE IF NOT EXISTS neighbor_snapshots (
        observer_id TEXT PRIMARY KEY,
        received_at REAL NOT NULL,
        topic TEXT NOT NULL,
        payload_json TEXT NOT NULL
      )
      """
    )
    neighbor_history.initialize(packet_db)
    packet_db.commit()


def _store_neighbor_snapshot(snapshot: Dict[str, Any], *, retained: bool = False) -> bool:
  observer_id = snapshot["observer_id"]
  with state_lock:
    existing = neighbor_snapshots.get(observer_id)
    existing_time = (
      float(existing.get("reported_at") or existing.get("received_at") or 0.0)
      if existing
      else 0.0
    )
    snapshot_time = float(snapshot.get("reported_at") or snapshot.get("received_at") or 0.0)
    if existing_time > snapshot_time:
      return False
  # MQTT ingest serializes replacements. Publish to memory only after commit;
  # never hold state_lock while waiting for the shared connection.
  if packet_db is not None:
    payload_json = json.dumps(snapshot, ensure_ascii=True, separators=(",", ":"))
    rows = neighbor_history.observations(existing, snapshot, retained=retained)
    with packet_db_lock, packet_db:
      packet_db.execute(
        """
        INSERT INTO neighbor_snapshots (observer_id, received_at, topic, payload_json)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(observer_id) DO UPDATE SET
          received_at = excluded.received_at,
          topic = excluded.topic,
          payload_json = excluded.payload_json
        """,
        (
          observer_id,
          float(snapshot.get("received_at") or 0.0),
          snapshot.get("topic") or "",
          payload_json,
        ),
      )
      neighbor_history.append(packet_db, rows)
  with state_lock:
    neighbor_snapshots[observer_id] = snapshot
  return True


def _delete_neighbor_snapshot(observer_id: str) -> bool:
  with state_lock:
    previous = neighbor_snapshots.get(observer_id)
  removed = previous is not None
  if packet_db is not None:
    rows = neighbor_history.observations(previous, None)
    with packet_db_lock, packet_db:
      cursor = packet_db.execute(
        "DELETE FROM neighbor_snapshots WHERE observer_id = ?",
        (observer_id,),
      )
      neighbor_history.append(packet_db, rows)
      removed = removed or cursor.rowcount > 0
  with state_lock:
    neighbor_snapshots.pop(observer_id, None)
  return removed


def _load_neighbor_snapshots() -> None:
  if packet_db is None:
    return
  with packet_db_lock:
    rows = packet_db.execute(
      "SELECT observer_id, payload_json FROM neighbor_snapshots ORDER BY received_at DESC"
    ).fetchall()
  loaded = {}
  for observer_id, payload_json in rows:
    normalized_id = _normalize_pubkey(observer_id)
    if not normalized_id:
      continue
    try:
      snapshot = json.loads(payload_json)
    except (TypeError, json.JSONDecodeError):
      continue
    if not isinstance(snapshot, dict) or snapshot.get("observer_id") != normalized_id:
      continue
    if not isinstance(snapshot.get("neighbors"), list):
      continue
    loaded[normalized_id] = snapshot
  with state_lock:
    neighbor_snapshots.update(loaded)


def _init_packet_db() -> None:
  global packet_db
  if not PACKET_DB_PATH:
    return
  os.makedirs(os.path.dirname(PACKET_DB_PATH), exist_ok=True)
  packet_db = sqlite3.connect(PACKET_DB_PATH, check_same_thread=False)
  packet_db.execute("PRAGMA journal_mode=WAL")
  packet_db.execute("PRAGMA synchronous=NORMAL")
  packet_db.execute("PRAGMA temp_store=MEMORY")
  packet_db.execute(
    """
    CREATE TABLE IF NOT EXISTS packets (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      ts REAL NOT NULL,
      topic TEXT NOT NULL,
      node_id TEXT,
      name TEXT,
      role TEXT,
      payload_text TEXT,
      payload_json TEXT
    )
    """
  )
  packet_db.execute("CREATE INDEX IF NOT EXISTS idx_packets_ts ON packets (ts)")
  packet_db.execute("CREATE INDEX IF NOT EXISTS idx_packets_node ON packets (node_id)")
  packet_db.execute(
    """
    CREATE TABLE IF NOT EXISTS traffic_events (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      ts REAL NOT NULL,
      dedupe_key TEXT NOT NULL,
      route_class TEXT NOT NULL,
      payload_class TEXT NOT NULL
    )
    """
  )
  traffic_columns = {
    row[1]
    for row in packet_db.execute("PRAGMA table_info(traffic_events)").fetchall()
  }
  for column_name, column_type in (
    ("node_id", "TEXT"),
    ("name", "TEXT"),
    ("topic", "TEXT"),
  ):
    if column_name not in traffic_columns:
      packet_db.execute(
        f"ALTER TABLE traffic_events ADD COLUMN {column_name} {column_type}"
      )
  packet_db.execute("CREATE INDEX IF NOT EXISTS idx_traffic_events_ts ON traffic_events (ts)")
  packet_db.execute(
    "CREATE INDEX IF NOT EXISTS idx_traffic_events_dedupe_ts ON traffic_events (dedupe_key, ts)"
  )
  packet_db.execute(
    """
    CREATE TABLE IF NOT EXISTS batteryinfo_events (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      ts REAL NOT NULL,
      dedupe_key TEXT NOT NULL,
      sender_timestamp INTEGER NOT NULL,
      node_id TEXT,
      packet_name TEXT,
      sender_name TEXT NOT NULL,
      topic TEXT NOT NULL,
      text TEXT NOT NULL,
      message_body TEXT NOT NULL,
      battery_v REAL NOT NULL,
      battery_percent INTEGER NOT NULL,
      temp_c REAL,
      humidity_percent REAL,
      pressure_hpa REAL,
      altitude_m REAL,
      key_fingerprint TEXT NOT NULL
    )
    """
  )
  packet_db.execute(
    "CREATE INDEX IF NOT EXISTS idx_batteryinfo_events_ts ON batteryinfo_events (ts)"
  )
  packet_db.execute(
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_batteryinfo_events_dedupe ON batteryinfo_events (dedupe_key)"
  )
  packet_db.commit()
  _ensure_neighbor_snapshots_table()


def _load_name_cache() -> None:
  if packet_db is None or PACKET_RETENTION_SECONDS <= 0:
    return
  with packet_db_lock:
    rows = packet_db.execute(
      """
      SELECT node_id, name
      FROM packets
      WHERE name IS NOT NULL AND name != ''
      ORDER BY ts DESC
      """
    ).fetchall()
  for node_id, name in rows:
    if not node_id or not name:
      continue
    if node_id not in name_cache:
      name_cache[node_id] = name


def _close_packet_db() -> None:
  global packet_db
  if packet_db is None:
    return
  try:
    packet_db.close()
  finally:
    packet_db = None


_writer = None


def _start_writer() -> None:
  global _writer
  if packet_db is not None and _writer is None:
    _writer = packet_writer.PacketWriter(
      packet_db, packet_db_lock, PACKET_RETENTION_SECONDS, BATTERYINFO_RETENTION_SECONDS,
    )


def _stop_writer(timeout: float = 30.0) -> None:
  """Call after producers stop and before closing SQLite, without holding packet_db_lock."""
  global _writer
  if _writer is not None:
    _writer.stop(timeout)
    _writer = None


def _flush_writer(timeout: float = 5.0) -> bool:
  """Wait for rows submitted so far. Never call with packet_db_lock held."""
  writer = _writer
  return writer is None or writer.flush(timeout)


def _writer_health() -> Dict[str, Any]:
  writer = _writer
  if writer is None:
    return {"running": False, "healthy": packet_db is None, "queue_depth": 0, "queue_capacity": 0}
  return writer.health()


def _save_packet(topic: str, payload_info: Dict[str, Any], node: NodeState) -> None:
  global last_packet_purge
  if packet_db is None or PACKET_RETENTION_SECONDS <= 0:
    return
  now = time.time()
  payload_text = payload_info.get("text") or ""
  payload_json = payload_info.get("json")
  payload_json_text = ""
  if payload_json is not None:
    payload_json_text = json.dumps(payload_json, ensure_ascii=True)
  values = (now, topic, node.node_id, node.name, node.role, payload_text, payload_json_text)
  writer = _writer
  if writer is not None:
    writer.submit(packet_writer.PACKET, values)
    return
  with packet_db_lock:
    last_packet_purge = packet_writer.write_sync(
      packet_db, (packet_writer.PACKET, values), PACKET_RETENTION_SECONDS,
      BATTERYINFO_RETENTION_SECONDS, last_packet_purge,
    )


def _fetch_packets(limit: int, node_id: Optional[str]) -> Dict[str, Any]:
  if packet_db is None or PACKET_RETENTION_SECONDS <= 0:
    return {"enabled": False, "packets": []}
  limit = max(1, min(limit, 1000))
  with packet_db_lock:
    if node_id:
      rows = packet_db.execute(
        """
        SELECT ts, topic, node_id, name, role, payload_text, payload_json
        FROM packets
        WHERE node_id = ?
        ORDER BY ts DESC
        LIMIT ?
        """,
        (node_id, limit),
      ).fetchall()
    else:
      rows = packet_db.execute(
        """
        SELECT ts, topic, node_id, name, role, payload_text, payload_json
        FROM packets
        ORDER BY ts DESC
        LIMIT ?
        """,
        (limit,),
      ).fetchall()
  packets = [
    {
      "ts": row[0],
      "topic": row[1],
      "node_id": row[2],
      "name": row[3],
      "role": row[4],
      "payload_text": _redact_sensitive_text(row[5] or ""),
      "payload_json": _redact_payload_json_text(row[6] or ""),
    }
    for row in rows
  ]
  return {"enabled": True, "packets": packets}


def _fetch_traffic_packets(start: float, end: float, limit: int) -> Dict[str, Any]:
  if packet_db is None:
    return {"enabled": False, "packets": []}
  start_ts = max(0.0, float(start or 0.0))
  end_ts = max(start_ts, float(end or start_ts))
  limit = max(1, min(int(limit or 0), TRAFFIC_DRILLDOWN_LIMIT))
  fetch_limit = max(limit * 4, 200)
  with packet_db_lock:
    rows = packet_db.execute(
      """
      SELECT ts, topic, node_id, name, role, payload_text, payload_json
      FROM packets
      WHERE ts >= ? AND ts < ? AND topic LIKE '%/packets'
      ORDER BY ts DESC
      LIMIT ?
      """,
      (start_ts, end_ts, fetch_limit),
    ).fetchall()

  packets = []
  seen: Set[str] = set()
  for row in rows:
    packet_event = _build_packet_event_from_row(row[1], row[6] or "", row[0], row[2], row[3])
    dedupe_key = packet_event.get("dedupe_key") if packet_event else None
    if dedupe_key and dedupe_key in seen:
      continue
    if dedupe_key:
      seen.add(dedupe_key)
    packets.append(
      {
        "ts": row[0],
        "topic": row[1],
        "node_id": row[2],
        "name": row[3],
        "role": row[4],
        "route": packet_event.get("route", "other") if packet_event else "other",
        "payload": packet_event.get("payload", "other") if packet_event else "other",
        "payload_text": _redact_sensitive_text(row[5] or ""),
        "payload_json": _redact_payload_json_text(row[6] or ""),
      }
    )
    if len(packets) >= limit:
      break
  return {
    "enabled": True,
    "start": start_ts,
    "end": end_ts,
    "packets": packets,
  }


def _collect_updates(tick, heartbeat):
  with ingest_gate:
    if tick:
      now = time.time()
      _expire_advert_roles(now)
      if delivery.interested("stats_update"):
        delivery.publish({"type": "stats_update", "stats": _build_stats(now)})
      else:
        _expire_activity(now)
    if heartbeat:
      delivery.publish({"type": "heartbeat"})
    return delivery.collect(lambda: _build_traffic(time.time(), include_history=False))


async def _broadcast_worker() -> None:
  next_tick = time.monotonic() + 1
  next_heartbeat = time.monotonic() + 10
  while not app.state.stopping.is_set():
    try:
      await asyncio.wait_for(app.state.stopping.wait(), timeout=delivery.interval)
      return
    except TimeoutError:
      pass
    now = time.monotonic()
    tick = now >= next_tick
    heartbeat = now >= next_heartbeat
    if tick:
      next_tick = now + 1
    if heartbeat:
      next_heartbeat = now + 10
    if tick or _has_ws_clients():
      batches = await asyncio.to_thread(_collect_updates, tick, heartbeat)
      delivery.distribute(batches)


def mqtt_on_connect(client, userdata, flags, reason_code, properties=None):
  now = time.time()
  failed = getattr(reason_code, "is_failure", reason_code not in (None, 0))
  with ingest_gate:
    with state_lock:
      broker_state["connected"] = not failed
      if not failed:
        broker_state["last_connect"] = now
      broker_state["last_error"] = "Connection refused" if failed else ""
    _queue_broadcast({"type": "broker_status", "broker": dict(broker_state)})
  if failed:
    return
  # Subscribe to every topic in MQTT_TOPICS. This allows multiple topics to be
  # specified using a comma-separated string in MQTT_TOPIC_RAW.
  for _topic in MQTT_TOPICS:
    if _topic:
      client.subscribe(_topic, qos=0)
  if SYS_TOPICS_ENABLED and MQTT_SYS_TOPIC:
    client.subscribe(MQTT_SYS_TOPIC, qos=0)


def mqtt_on_disconnect(client, userdata, disconnect_flags=None, reason_code=None, properties=None):
  now = time.time()
  error = reason_code if reason_code is not None else disconnect_flags
  with ingest_gate:
    with state_lock:
      broker_state["connected"] = False
      broker_state["last_disconnect"] = now
      broker_state["last_error"] = str(error) if error is not None else ""
    _queue_broadcast({"type": "broker_status", "broker": dict(broker_state)})


def mqtt_on_message(client, userdata, msg: mqtt.MQTTMessage):
  # Exceptions escaping a callback can terminate Paho's network thread.
  global callback_errors, last_rx_at
  last_rx_at = time.time()
  try:
    with ingest_gate:
      _ingest(msg)
  except Exception as exc:
    callback_errors += 1
    print(f"[mqtt-dashboard] MQTT callback failed: {type(exc).__name__}", flush=True)


def _ingest(msg: mqtt.MQTTMessage):
  payload_info = _decode_payload(msg.payload)
  topic = msg.topic
  should_broadcast = _has_ws_clients()
  now = time.time()

  if _is_sys_topic(topic):
    sys_value = _update_sys(topic, payload_info)
    if should_broadcast:
      _queue_broadcast(
        {
          "type": "sys_update",
          "topic": topic,
          "value": sys_value,
          "received_at": time.time(),
        }
      )
    return

  if _should_ignore_retained_message(topic, msg):
    return

  tombstone_observer_id = _neighbors_observer_from_topic(topic)
  # Live forwarding may clear RETAIN even when the publisher deletes retained state.
  if tombstone_observer_id and not msg.payload:
    neighbor_updated = _delete_neighbor_snapshot(tombstone_observer_id)
    if should_broadcast and neighbor_updated:
      _notify_topology(tombstone_observer_id)
    return

  neighbor_snapshot = _normalize_neighbors_snapshot(topic, payload_info.get("json"), now)
  neighbor_updated = bool(neighbor_snapshot and _store_neighbor_snapshot(
    neighbor_snapshot, retained=bool(getattr(msg, "retain", False)),
  ))

  packet_event = _extract_packet_event(topic, payload_info)
  evidence = traffic_insights.signed_advert_role(payload_info.get("json")) if packet_event else None
  changed = _remember_advert(evidence, now) if evidence else None
  node = _update_node(topic, payload_info)
  _publish_role_changes(changed, now)
  _record_message()
  _save_packet(topic, payload_info, node)
  unique_packet_event = _record_traffic_event(packet_event)
  if BATTERYINFO_ENABLED:
    _record_batteryinfo_event(topic, payload_info, node, now)
  if not should_broadcast:
    return
  if delivery.interested("node_update"):
    _queue_broadcast({"type": "node_update", "node": node.to_dict(now),
                      "stats": _build_stats(now)})
  if unique_packet_event and delivery.interested("traffic_update"):
    update = {"type": "traffic_update", "event": unique_packet_event}
    if delivery.interested(legacy=True):
      update["traffic"] = _build_traffic(now, include_history=False)
    _queue_broadcast(update)
  if neighbor_updated:
    _notify_topology(neighbor_snapshot["observer_id"])


def _load_role_overrides() -> Dict[str, str]:
  if not ROLE_OVERRIDES_FILE:
    return {}
  if not os.path.exists(ROLE_OVERRIDES_FILE):
    return {}
  try:
    with open(ROLE_OVERRIDES_FILE, "r", encoding="utf-8") as handle:
      raw = json.load(handle)
  except (OSError, json.JSONDecodeError):
    return {}
  if not isinstance(raw, dict):
    return {}
  overrides: Dict[str, str] = {}
  for key, value in raw.items():
    if not key:
      continue
    role = _normalize_role(value, override=True)
    if role:
      overrides[_normalize_pubkey(key) or str(key).strip()] = role
  return overrides


def start_mqtt() -> None:
  global mqtt_client
  if mqtt_client is not None:
    return

  transport = "websockets" if MQTT_TRANSPORT == "websockets" else "tcp"
  mqtt_client = mqtt.Client(
    mqtt.CallbackAPIVersion.VERSION2,
    client_id=(MQTT_CLIENT_ID or None),
    transport=transport,
  )
  mqtt_client.reconnect_delay_set(min_delay=1, max_delay=30)

  if transport == "websockets":
    headers = None
    if MQTT_AUTH_TOKEN:
      header_name = MQTT_AUTH_TOKEN_HEADER or "Authorization"
      token_value = MQTT_AUTH_TOKEN
      if MQTT_AUTH_TOKEN_SCHEME:
        token_value = f"{MQTT_AUTH_TOKEN_SCHEME} {MQTT_AUTH_TOKEN}"
      headers = {header_name: token_value}
    mqtt_client.ws_set_options(path=MQTT_WS_PATH, headers=headers)

  if MQTT_USERNAME:
    mqtt_client.username_pw_set(MQTT_USERNAME, MQTT_PASSWORD)

  if MQTT_TLS:
    if MQTT_CA_CERT:
      mqtt_client.tls_set(ca_certs=MQTT_CA_CERT)
    else:
      mqtt_client.tls_set()
    if MQTT_TLS_INSECURE:
      mqtt_client.tls_insecure_set(True)

  mqtt_client.on_connect = mqtt_on_connect
  mqtt_client.on_disconnect = mqtt_on_disconnect
  mqtt_client.on_message = mqtt_on_message

  mqtt_client.connect_async(MQTT_HOST, MQTT_PORT, keepalive=30)
  mqtt_client.loop_start()


def stop_mqtt() -> None:
  global mqtt_client
  if mqtt_client is None:
    return
  try:
    # Do not acquire ingest_gate here: the active callback can be waiting on
    # backpressure. Allow it to finish, then drain both workers in lifespan.
    if _writer is not None:
      _writer.release_producer()
    if _decoder is not None:
      with _decoder.condition:
        _decoder.closing = True
        _decoder.condition.notify_all()
    mqtt_client.on_message = None
    try:
      mqtt_client.disconnect()
    finally:
      mqtt_client.loop_stop()
  finally:
    mqtt_client = None


async def _stop_broadcast():
  app.state.stopping.set()
  await app.state.broadcast_task


@app.get("/health")
def health() -> JSONResponse:
  client = mqtt_client
  thread = getattr(client, "_thread", None)
  alive = bool(thread and thread.is_alive())
  connected = bool(client and client.is_connected())
  task = getattr(app.state, "broadcast_task", None)
  running = bool(task and not task.done())
  writer = _writer_health()
  decoder = _decoder_health()
  index = getattr(app.state, "insights", None)
  index_health = index.health() if index else {"enabled": False}
  ready = (connected and alive and running and writer["healthy"] and decoder["healthy"]
           and (not index or (index_health["running"] and not index_health["last_error"])))
  return JSONResponse(status_code=200 if ready else 503, content={
    "status": "ok" if ready else "degraded",
    "version": APP_VERSION,
    "uptime_seconds": int(time.monotonic() - started_at),
    "mqtt": {"connected": connected, "network_loop_alive": alive,
             "last_rx_at": last_rx_at, "callback_errors_total": callback_errors},
    "broadcaster": {"task_running": running, **delivery.health()},
    "writer": writer, "decoder": decoder, "traffic_index": index_health,
  })


@app.middleware("http")
async def api_token_middleware(request: Request, call_next):
  if _is_protected_path(request.url.path):
    if not _is_api_authorized(request.headers, request.query_params):
      return JSONResponse(status_code=401, content={"detail": "Unauthorized"})
  return await call_next(request)


def _app_shortcuts():
  pages = [("Dashboard", "/"), ("Traffic", "/traffic"), ("Neighbors", "/neighbors")]
  if BATTERYINFO_ENABLED:
    pages.append(("Battery", "/batteryinfo"))
  return [{"name": name, "url": path} for name, path in pages]


@app.get("/pwa-icons/{name}", include_in_schema=False)
async def install_icon(name: str) -> Response:
  if name not in pwa_icons.VARIANTS:
    raise HTTPException(404)
  png = await app.state.icons.get(name, DASH_LOGO_URL, STATIC_DIR)
  headers = {"Cache-Control": "no-store"}
  if not png:
    return FileResponse(pwa_icons.BUNDLED / name, media_type="image/png", headers=headers)
  return Response(png, media_type="image/png", headers=headers)


@app.get("/manifest.webmanifest", include_in_schema=False)
async def manifest() -> JSONResponse:
  name = DASH_TITLE.strip() or "MQTT Observatory"
  return JSONResponse({
    "id": "/", "start_url": "/", "scope": "/", "display": "standalone",
    "name": name, "short_name": name, "description": DASH_DESCRIPTION,
    "theme_color": "#09111b", "background_color": "#09111b",
    "shortcuts": _app_shortcuts(),
    "icons": [
      {"src": pwa_icons.icon_url(filename, DASH_LOGO_URL, APP_VERSION), "sizes": f"{size}x{size}",
       "type": "image/png", "purpose": purpose}
      for filename, (size, purpose) in pwa_icons.MANIFEST.items()
    ],
  }, media_type="application/manifest+json", headers={"Cache-Control": "no-store"})


@app.get("/sw.js", include_in_schema=False)
def service_worker() -> Response:
  # Bundle the static fallback with its worker so upgrades are atomic and
  # offline use never requires fetching or storing any dashboard responses.
  pages = [page["url"] for page in _app_shortcuts()]
  offline = _load_html_template(os.path.join(STATIC_DIR, "pwa", "offline.html"))
  worker = _load_html_template(os.path.join(STATIC_DIR, "sw.js"))
  return Response(
    f"// Dashboard {APP_VERSION}\nconst pages = {json.dumps(pages)};\n"
    f"const offline = {json.dumps(offline)};\n{worker}",
    media_type="text/javascript", headers={"Cache-Control": "no-store"},
  )


def _page_response(html: str) -> HTMLResponse:
  # The shell selects the release-specific assets. Keep the assets cacheable, not the shell.
  return HTMLResponse(html, headers={"Cache-Control": "no-store"})


@app.get("/")
async def index(request: Request) -> HTMLResponse:
  return _page_response(_render_index_html(str(request.url)))


@app.get("/traffic")
async def traffic(request: Request) -> HTMLResponse:
  return _page_response(_render_traffic_html(str(request.url)))


@app.get("/neighbors")
async def neighbors(request: Request) -> HTMLResponse:
  return _page_response(_render_neighbors_html(str(request.url)))


@app.get("/neighbors/history")
def neighbors_history(
  node: Optional[str] = Query(None, pattern="^[0-9a-fA-F]{64}$"),
  peer: Optional[str] = Query(None, pattern="^[0-9a-fA-F]{64}$"),
  limit: int = Query(neighbor_history.MAX_EVENTS, ge=1, le=neighbor_history.MAX_EVENTS),
) -> JSONResponse:
  if peer and not node:
    raise HTTPException(status_code=422, detail="A peer requires an observing node")
  return JSONResponse(neighbor_history.history(packet_db, packet_db_lock, node, peer, limit),
                      headers={"Cache-Control": "no-store"})


@app.get("/neighbors/data")
def neighbors_data() -> JSONResponse:
  return JSONResponse(_build_neighbors_topology())


@app.get("/batteryinfo")
async def batteryinfo(request: Request) -> HTMLResponse:
  if not BATTERYINFO_ENABLED:
    raise HTTPException(status_code=404, detail="Not Found")
  return _page_response(_render_batteryinfo_html(str(request.url)))


@app.get("/batteryinfo/data")
def batteryinfo_data() -> JSONResponse:
  if not BATTERYINFO_ENABLED:
    raise HTTPException(status_code=404, detail="Not Found")
  return JSONResponse(_fetch_batteryinfo())


@app.get("/snapshot")
def snapshot() -> JSONResponse:
  return JSONResponse(_build_snapshot())


@app.get("/stats")
def stats() -> JSONResponse:
  return JSONResponse(_build_stats(time.time()))


@app.get("/packets")
def packets(
  limit: int = Query(100, ge=1, le=1000),
  node_id: Optional[str] = Query(None),
) -> JSONResponse:
  return JSONResponse(_fetch_packets(limit, node_id))


@app.get("/traffic/window")
def traffic_window(seconds: int = Query(0, ge=0, le=86400)) -> JSONResponse:
  index = getattr(app.state, "insights", None)
  return JSONResponse(traffic_insights.window(index, seconds, _build_bursts),
                      headers={"Cache-Control": "no-store"})


@app.get("/traffic/interval")
def traffic_interval(
  start: float = Query(..., ge=0), end: float = Query(..., ge=0),
  limit: int = Query(50, ge=1, le=TRAFFIC_DRILLDOWN_LIMIT),
  before: Optional[int] = Query(None, ge=1, le=9223372036854775807),
  through: Optional[int] = Query(None, ge=0, le=9223372036854775807),
) -> JSONResponse:
  index = getattr(app.state, "insights", None)
  return JSONResponse(traffic_insights.interval(index, start, end, limit, before, through),
                      headers={"Cache-Control": "no-store"})


@app.get("/traffic/packets")
def traffic_packets(
  start: float = Query(..., ge=0),
  end: float = Query(..., ge=0),
  limit: int = Query(80, ge=1, le=TRAFFIC_DRILLDOWN_LIMIT),
) -> JSONResponse:
  return JSONResponse(_fetch_traffic_packets(start, end, limit))


def _subscribe(viewer, requested_page):
  with ingest_gate:
    page = viewer.page
    if page is None:
      snapshot = _build_snapshot(include_traffic=requested_page not in {"dashboard", "neighbors"})
    else:
      now = time.time()
      snapshot = {"broker": dict(broker_state), "revision": 0}
      if page == "dashboard":
        snapshot["stats"] = _build_stats(now)
        with state_lock:
          snapshot["nodes"] = [node.to_dict(now) for node in nodes.values()]
          snapshot["sys_topics"] = dict(sys_topics)
      elif page == "traffic":
        snapshot["traffic"] = _build_traffic(now)
      elif page == "neighbors":
        snapshot["neighbors"] = _build_neighbors_topology()
    delivery.activate(viewer)
  return {"type": "snapshot", **snapshot}


async def _watch_disconnect(ws):
  while True:
    if (await ws.receive())["type"] == "websocket.disconnect":
      return


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
  requested = ws.query_params.get("page")
  scoped = ws.query_params.get("stream") == "2" and requested in PAGES
  if scoped and requested == "battery" and not BATTERYINFO_ENABLED:
    await ws.close(code=1008)
    return
  viewer = Viewer(requested if scoped else None)
  await ws.accept()
  try:
    snapshot = await asyncio.to_thread(_subscribe, viewer, requested)
    async with asyncio.timeout(delivery.timeout):
      await ws.send_json(snapshot)
    # Both tasks belong to the ASGI cancellation scope. A peer disconnect
    # cancels even a blocked send, and a send timeout closes the receiver.
    async with anyio.create_task_group() as group:
      async def send_updates():
        try:
          await delivery.sender(ws, viewer)
        except (WebSocketDisconnect, OSError, TimeoutError):
          pass
        finally:
          group.cancel_scope.cancel()

      group.start_soon(send_updates)
      await _watch_disconnect(ws)
      group.cancel_scope.cancel()
      return
  except (WebSocketDisconnect, OSError, TimeoutError):
    pass
  finally:
    delivery.remove(viewer)
  try:
    async with asyncio.timeout(1):
      await ws.close(code=1013)
  except (WebSocketDisconnect, OSError, TimeoutError, RuntimeError):
    pass
