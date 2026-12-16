"""Render install icons from the operator's logo, never from a request URL."""
import asyncio
from hashlib import sha256
from io import BytesIO
import math
from pathlib import Path
import time
from urllib.parse import unquote, urljoin, urlsplit
from struct import error as StructError

import httpx2
from PIL import Image, ImageOps


APPLE = "apple-touch-icon.png"
MANIFEST = {f"{stem}-{size}.png": (size, purpose)
            for stem, purpose in (("icon", "any"), ("maskable", "maskable"))
            for size in (192, 512)}
VARIANTS = {**MANIFEST, APPLE: (180, "apple")}
BUNDLED = Path(__file__).parent / "static" / "pwa"
MAX_BYTES = 4 * 1024 * 1024
MAX_PIXELS = 4096 * 4096


def logo_type(logo: str) -> str:
  """Validate the public setting consistently for favicon and install icons."""
  if not logo or logo.startswith("//") or "\\" in logo or any(ord(c) < 32 for c in logo):
    return ""
  try:
    parts = urlsplit(logo)
    if parts.scheme or parts.netloc:
      if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None
          or parts.port == 0 or parts.netloc.endswith(":") or any(c.isspace() for c in parts.netloc)):
        return ""
  except ValueError:
    return ""
  suffix = Path(parts.path).suffix.lower()
  return {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}.get(suffix, "")


def icon_url(name: str, logo: str, version: str) -> str:
  if not logo_type(logo):
    return f"/static/pwa/{name}?v={version}"
  revision = sha256(logo.encode()).hexdigest()[:16]
  return f"/pwa-icons/{name}?v={version}-{revision}"


async def _remote(logo: str) -> bytes:
  # Only the configured URL, no browser credentials, environment proxies or redirects.
  async with asyncio.timeout(3), httpx2.AsyncClient(trust_env=False, follow_redirects=False) as client:
    async with client.stream("GET", logo, headers={"Accept-Encoding": "identity"}) as response:
      if response.status_code != 200 or response.headers.get("content-encoding", "identity") != "identity":
        raise ValueError("Unavailable logo")
      data = bytearray()
      async for chunk in response.aiter_raw():
        if len(data) + len(chunk) > MAX_BYTES:
          raise ValueError("Logo too large")
        data.extend(chunk)
      return bytes(data)


def _local(logo: str, directory: str) -> bytes:
  path = unquote(urlsplit(urljoin("/", logo)).path)
  root = Path(directory).resolve()
  if not path.startswith("/static/"):
    raise ValueError("Not a dashboard asset")
  file = (root / path[len("/static/"):]).resolve()
  if not file.is_relative_to(root) or not file.is_file():
    raise ValueError("Not a regular static file")
  with file.open("rb") as stream:
    return stream.read(MAX_BYTES + 1)


def _render(data: bytes) -> dict[str, bytes]:
  if len(data) > MAX_BYTES:
    raise ValueError("Logo too large")
  with Image.open(BytesIO(data), formats=("PNG", "JPEG")) as source:
    if source.width * source.height > MAX_PIXELS:
      raise ValueError("Logo too large")
    ImageOps.exif_transpose(source, in_place=True)
    logo = source.convert("RGBA")
    if logo.getbbox() is None:
      raise ValueError("Empty logo")
  icons = {}
  for name, (size, purpose) in VARIANTS.items():
    # Keep the entire rectangle inside the maskable icon's 80% safe circle.
    scale = size / max(logo.size)
    if purpose == "maskable":
      scale = 0.8 * size / math.hypot(*logo.size)
    dimensions = tuple(max(1, int(side * scale)) for side in logo.size)
    scaled = logo.resize(dimensions, Image.Resampling.LANCZOS)
    offset = ((size - scaled.width) // 2, (size - scaled.height) // 2)
    if purpose == "any":
      canvas = Image.new("RGBA", (size, size))
      canvas.paste(scaled, offset)
    else:
      canvas = Image.new("RGB", (size, size), "#09111b")
      canvas.paste(scaled, offset, scaled)
    output = BytesIO()
    canvas.save(output, "PNG")
    icons[name] = output.getvalue()
  return icons


class IconCache:
  """One set per service, coalescing concurrent requests for different sizes."""

  def __init__(self):
    self.lock = asyncio.Lock()
    self.key = None
    self.expires = 0.0
    self.icons = {}

  async def get(self, name: str, logo: str, directory: str) -> bytes | None:
    if not logo_type(logo):
      return None
    async with self.lock:
      if self.key != (logo, directory) or time.monotonic() >= self.expires:
        try:
          if urlsplit(logo).scheme in ("http", "https"):
            data = await _remote(logo)
          else:
            data = await asyncio.to_thread(_local, logo, directory)
          self.icons = await asyncio.to_thread(_render, data)
        except (httpx2.HTTPError, httpx2.InvalidURL, OSError, ValueError, SyntaxError,
                Image.DecompressionBombError, StructError, OverflowError):
          self.icons = {}
        self.key = (logo, directory)
        self.expires = time.monotonic() + (300 if self.icons else 30)
      return self.icons.get(name)
