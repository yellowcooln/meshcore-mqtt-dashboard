"""Optional links to an operator-selected MeshCore node analyzer."""
import asyncio
import json
import os
import re
from threading import BoundedSemaphore
from urllib.parse import urlsplit
from uuid import UUID

import httpx2
from fastapi.responses import PlainTextResponse, RedirectResponse


_SLOTS = BoundedSemaphore(4)
_TIMEOUT = 5.0
_MAX_BYTES = 64 * 1024
_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


def _root(value: str) -> str:
  # Public site roots only. Never embed URL credentials or query tokens.
  if not value or not value.isascii() or re.search(r'[^a-zA-Z0-9:/._~\[\]-]', value):
    return ""
  try:
    parts = urlsplit(value)
    if (parts.scheme not in {"http", "https"} or not parts.hostname
        or parts.netloc.endswith(":") or parts.port == 0
        or any(piece in (".", "..") for piece in parts.path.split("/"))):
      return ""
  except ValueError:
    return ""
  return parts.geturl().rstrip("/") + "/"


def selected() -> tuple[str, str]:
  beacon = _root(os.getenv("BEACON_URL", "").strip())
  if beacon:
    return "Beacon", beacon
  core = _root(os.getenv("CORESCOPE_URL", "").strip().removesuffix("#/").removesuffix("#"))
  return ("CoreScope", core) if core else ("", "")


async def _lookup(root: str, key: str) -> str | None:
  # Beacon's node ID is local to the instance. Only the fixed operator origin
  # is contacted. Never proxy a browser's credentials, cookies or redirects.
  async with asyncio.timeout(_TIMEOUT), httpx2.AsyncClient(
    timeout=_TIMEOUT, trust_env=False, follow_redirects=False,
  ) as client:
    async with client.stream(
      "GET", root + "api/v1/nodes", params={"pubkey": key, "limit": 1},
      headers={"Accept": "application/json", "Accept-Encoding": "identity",
               "User-Agent": "MeshCore-MQTT-Dashboard (Beacon node lookup)"},
    ) as response:
      if response.status_code != 200 or response.headers.get("content-encoding", "identity") != "identity":
        raise ValueError("Unavailable node directory")
      body = bytearray()
      async for chunk in response.aiter_raw():
        if len(body) + len(chunk) > _MAX_BYTES:
          raise ValueError("Unexpected response size")
        body.extend(chunk)
  data = json.loads(body)
  if not isinstance(data, dict) or data.get("hasMore") is not False:
    raise ValueError("Incomplete response")
  items = data.get("items")
  if items == []:
    return None
  if not isinstance(items, list) or len(items) != 1:
    raise ValueError("Missing or ambiguous result")
  node = items[0]
  if (not isinstance(node, dict) or not isinstance(node.get("publicKey"), str)
      or node["publicKey"].lower() != key or not isinstance(node.get("id"), str)):
    raise ValueError("Mismatched node")
  return str(UUID(node["id"]))


async def beacon_node(public_key: str):
  provider, root = selected()
  if provider != "Beacon":
    return PlainTextResponse("Beacon links are disabled.", 404, headers=_HEADERS)
  if not re.fullmatch(r"[a-fA-F0-9]{64}", public_key):
    return PlainTextResponse("A full node public key is required.", 400, headers=_HEADERS)
  if not _SLOTS.acquire(blocking=False):
    return PlainTextResponse("Beacon lookup is busy. Try again shortly.", 503, headers=_HEADERS)
  try:
    node_id = await _lookup(root, public_key.lower())
  except (httpx2.HTTPError, httpx2.InvalidURL, OSError, ValueError, RecursionError):
    return PlainTextResponse("Could not verify this node with Beacon. Try again later.",
                             502, headers=_HEADERS)
  finally:
    _SLOTS.release()
  if not node_id:
    return PlainTextResponse("This Beacon instance has no record for that node.",
                             404, headers=_HEADERS)
  return RedirectResponse(f"{root}?tab=Nodes&node={node_id}", status_code=302, headers=_HEADERS)
