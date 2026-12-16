from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from threading import Thread
import re
import struct
import subprocess
from pathlib import Path

import app
import pytest
from PIL import Image


@pytest.mark.parametrize("battery", [False, True])
def test_manifest_uses_public_branding_and_enabled_pages(client, monkeypatch, battery):
  monkeypatch.setattr(app, "BATTERYINFO_ENABLED", battery)
  monkeypatch.setattr(app, "DASH_TITLE", 'North & West "Mesh"')
  monkeypatch.setattr(app, "DASH_API_TOKEN", "private-token")
  monkeypatch.setattr(app, "DASH_LOGO_URL", "")
  monkeypatch.setattr(app, "DASH_EXTERNAL_URL", "https://example.org/")
  response = client.get("/manifest.webmanifest")
  assert response.status_code == 200
  assert response.headers["content-type"] == "application/manifest+json"
  assert "no-store" in response.headers["cache-control"]
  assert "private-token" not in response.text and "example.org" not in response.text
  manifest = response.json()
  assert manifest["name"] == manifest["short_name"] == app.DASH_TITLE
  assert manifest["id"] == manifest["start_url"] == manifest["scope"] == "/"
  assert manifest["display"] == "standalone"
  routes = ["/", "/traffic", "/neighbors"] + (["/batteryinfo"] if battery else [])
  assert [shortcut["url"] for shortcut in manifest["shortcuts"]] == routes
  assert all(shortcut["name"] for shortcut in manifest["shortcuts"])
  assert {(i["purpose"], i["sizes"]) for i in manifest["icons"]} == {
    (purpose, size) for purpose in ("any", "maskable") for size in ("192x192", "512x512")
  }
  for icon in manifest["icons"]:
    assert icon["src"].startswith("/static/pwa/")
    png = client.get(icon["src"])
    assert png.headers["content-type"] == icon["type"] == "image/png"
    assert png.content.startswith(b"\x89PNG\r\n\x1a\n")
    assert "%dx%d" % struct.unpack(">II", png.content[16:24]) == icon["sizes"]


@pytest.mark.parametrize("route", ["/", "/traffic", "/neighbors", "/batteryinfo"])
def test_install_head(client, monkeypatch, route):
  monkeypatch.setattr(app, "BATTERYINFO_ENABLED", True)
  monkeypatch.setattr(app, "DASH_TITLE", 'Mesh "</head> & Lake"')
  monkeypatch.setattr(app, "DASH_LOGO_URL", "/static/logo.png")
  head = client.get(route).text.split("</head>")[0]
  assert head.count('rel="manifest" href="/manifest.webmanifest"') == 1
  assert 'name="theme-color" content="#09111b"' in head
  assert 'name="apple-mobile-web-app-title" content="Mesh &quot;&lt;/head&gt; &amp; Lake&quot;"' in head
  assert 'rel="icon" type="image/png" href="http://testserver/static/logo.png"' in head
  touch = re.search(r'rel="apple-touch-icon" sizes="180x180" href="([^"]+)"', head)
  assert touch and struct.unpack(">II", client.get(touch[1]).content[16:24]) == (180, 180)
  assert f'<script defer src="/static/pwa/install.js?v={app.APP_VERSION}"></script>' in head


def install_icons(client):
  manifest = client.get("/manifest.webmanifest").json()
  icons = {icon["src"]: (int(icon["sizes"].split("x")[0]), icon["purpose"]) for icon in manifest["icons"]}
  assert set(icons.values()) == {(s, p) for s in (192, 512) for p in ("any", "maskable")}
  touch = set()
  for route in ("/", "/neighbors", "/traffic", "/batteryinfo"):
    head = client.get(route).text.split("</head>")[0]
    link, = re.findall(r'rel="apple-touch-icon" sizes="180x180" href="([^"]+)"', head)
    touch.add(link)
  url, = touch
  icons[url] = (180, "apple")
  assert len(icons) == 5
  return icons


def test_custom_logo_brands_all_install_icons(client, monkeypatch, tmp_path):
  monkeypatch.setattr(app, "BATTERYINFO_ENABLED", True)
  monkeypatch.setattr(app, "STATIC_DIR", str(tmp_path))
  monkeypatch.setattr(app, "DASH_LOGO_URL", "/static/Team%20North.PNG?rev=3&size=large")
  color = (247, 83, 17)
  Image.new("RGB", (256, 128), color).save(tmp_path / "Team North.PNG")
  for url, (size, purpose) in install_icons(client).items():
    response = client.get(url)
    assert response.status_code == 200 and response.headers["content-type"] == "image/png"
    with Image.open(BytesIO(response.content)) as icon:
      assert icon.size == (size, size)
      rgb = icon.convert("RGB")
      assert rgb.getpixel((size // 2, size // 2)) == color
      assert rgb.getpixel((size // 2, 1)) != color  # no stretching
      if purpose == "maskable":
        assert icon.mode == "RGB" and rgb.getpixel((size // 8, size // 2)) != color
      else:
        assert rgb.getpixel((size // 8, size // 2)) == color


@pytest.fixture
def logo_server():
  output = BytesIO()
  Image.new("RGB", (480, 480), "#f55311").save(output, "JPEG")
  requests = []

  class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
      pass

    def do_GET(self):
      requests.append((self.path, self.headers))
      if self.path == "/moved.png":
        self.send_response(302)
        self.send_header("Location", "/other.jpg")
        self.end_headers()
        return
      self.send_response(404 if self.path == "/missing.jpg" else 200)
      self.send_header("Content-Type", "image/jpeg")
      self.end_headers()
      self.wfile.write(b"<html>login</html>" if self.path == "/login.jpg" else output.getvalue())

  with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
    thread = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    try:
      yield f"http://127.0.0.1:{server.server_port}", requests
    finally:
      server.shutdown()
      thread.join()


def test_external_jpeg_is_fetched_once_without_browser_credentials(client, monkeypatch, logo_server):
  host, requests = logo_server
  path = "/brand.JpEg?v=12&name=__DASH_EXTERNAL_LINK__"
  monkeypatch.setattr(app, "DASH_LOGO_URL", host + path)
  monkeypatch.setattr(app, "BATTERYINFO_ENABLED", True)
  monkeypatch.setattr(app, "DASH_API_TOKEN", "test-secret")
  icons = install_icons(client)
  assert not requests and host not in client.get("/manifest.webmanifest").text
  headers = {"Authorization": "Bearer test-secret", "Cookie": "sid=private", "X-Dashboard-Token": "test-secret",
             "Referer": "https://dashboard.example/", "Host": "unrelated.example"}
  with ThreadPoolExecutor(max_workers=5) as pool:
    for result in pool.map(lambda url: client.get(url, headers=headers), icons):
      with Image.open(BytesIO(result.content)) as image:
        assert image.format == "PNG"
        r, g, b = image.getpixel((image.width // 2, image.height // 2))[:3]
        assert r > 240 and g < 90 and b < 25
  (target, sent), = requests
  assert target == path
  assert not any(key in sent for key in headers if key != "Host")
  assert sent["Host"] == host.removeprefix("http://")
  assert host + path.replace("&", "&amp;") in client.get("/").text


@pytest.mark.parametrize("bad", ["", "//cdn.example/logo.png", "file:///static/logo.png", "data:image/png,x.png",
                                 "https://[bad/logo.png", "http://example.org:99999/logo.jpg", "/static/logo.svg",
                                 "https://user:private@example.org/logo.png", "https://bad host/logo.jpg"])
def test_invalid_logo_uses_bundled_icons_without_breaking_pages(client, monkeypatch, bad):
  monkeypatch.setattr(app, "BATTERYINFO_ENABLED", True)
  default = install_icons(client)
  monkeypatch.setattr(app, "DASH_LOGO_URL", bad)
  assert install_icons(client) == default
  assert 'rel="icon"' not in client.get("/").text


def test_broken_local_logo_falls_back_to_each_exact_bundled_image(client, monkeypatch, tmp_path):
  monkeypatch.setattr(app, "BATTERYINFO_ENABLED", True)
  original = {variant: client.get(src).content for src, variant in install_icons(client).items()}
  root = tmp_path / "static"
  root.mkdir()
  (root / "bad.png").write_bytes(b"not an image")
  Image.new("RGB", (32, 32), "red").save(tmp_path / "outside.png")
  (root / "link.png").symlink_to(tmp_path / "outside.png")
  monkeypatch.setattr(app, "STATIC_DIR", str(root))
  for path in ("missing.png", "bad.png", "link.png", "%2e%2e/outside.png"):
    monkeypatch.setattr(app, "DASH_LOGO_URL", "/static/" + path)
    for src, variant in install_icons(client).items():
      assert client.get(src).content == original[variant]
  assert client.get("/pwa-icons/other.png").status_code == 404


@pytest.mark.parametrize("path", ["/moved.png", "/missing.jpg", "/login.jpg", "/large.jpg", "/pixels.jpg"])
def test_unusable_remote_logo_uses_local_fallback(client, monkeypatch, logo_server, path):
  host, requests = logo_server
  monkeypatch.setattr(app, "BATTERYINFO_ENABLED", True)
  originals = {variant: client.get(src).content for src, variant in install_icons(client).items()}
  monkeypatch.setattr(app, "DASH_LOGO_URL", host + path)
  if path == "/large.jpg":
    monkeypatch.setattr(app.pwa_icons, "MAX_BYTES", 128)
  if path == "/pixels.jpg":
    monkeypatch.setattr(app.pwa_icons, "MAX_PIXELS", 64)
  for src, variant in install_icons(client).items():
    response = client.get(src + "&url=" + host + "/other.jpg", follow_redirects=False)
    assert response.status_code == 200 and response.content == originals[variant]
    assert response.headers["cache-control"] == "no-store"
  assert [url for url, _ in requests] == [path]


def test_logo_recovery_and_alpha_handling(client, monkeypatch, tmp_path):
  monkeypatch.setattr(app, "STATIC_DIR", str(tmp_path))
  monkeypatch.setattr(app, "DASH_LOGO_URL", "static/logo.png")
  monkeypatch.setattr(app, "BATTERYINFO_ENABLED", True)
  icons = install_icons(client)
  url = next(iter(icons))
  fallback = client.get(url).content
  art = Image.new("RGBA", (128, 128))
  art.paste("#eec011", (32, 32, 96, 96))
  art.save(tmp_path / "logo.png")
  app.app.state.icons.expires = 0  # next request retries the same URL
  for src, (size, purpose) in icons.items():
    data = client.get(src).content
    assert data != fallback
    with Image.open(BytesIO(data)) as image:
      assert image.convert("RGB").getpixel((size // 2, size // 2)) == (238, 192, 17)
      if purpose == "any":
        assert image.getchannel("A").getpixel((0, 0)) == 0
      else:
        assert image.getpixel((0, 0)) == (9, 17, 27)
  monkeypatch.setattr(app, "DASH_LOGO_URL", "static/next.png")
  assert icons.keys().isdisjoint(install_icons(client))


def test_fully_transparent_image_is_not_a_usable_icon(client, monkeypatch, tmp_path):
  monkeypatch.setattr(app, "STATIC_DIR", str(tmp_path))
  monkeypatch.setattr(app, "BATTERYINFO_ENABLED", True)
  icons = install_icons(client)
  original = client.get(next(iter(icons))).content
  Image.new("RGBA", (64, 64)).save(tmp_path / "empty.png")
  monkeypatch.setattr(app, "DASH_LOGO_URL", "/static/empty.png")
  assert client.get(next(iter(install_icons(client)))).content == original


def run_js(harness, script, *args):
  result = subprocess.run(["node", str(Path(__file__).with_name(harness)), *args], input=script,
                          text=True, capture_output=True, timeout=10)
  assert result.returncode == 0, result.stderr


def test_offer_requires_native_prompt_in_secure_browser_tab(client):
  response = client.get("/static/pwa/install.js")
  assert response.status_code == 200
  run_js("pwa_install.cjs", response.text)


@pytest.mark.parametrize("battery", [False, True])
def test_worker_limits_offline_fallback_to_enabled_pages(client, monkeypatch, battery):
  monkeypatch.setattr(app, "BATTERYINFO_ENABLED", battery)
  for setting in ("DASH_TITLE", "DASH_API_TOKEN", "MQTT_PASSWORD", "BATTERYINFO_CHANNEL_KEY"):
    monkeypatch.setattr(app, setting, "not-for-offline")
  worker = client.get("/sw.js")
  assert worker.status_code == 200
  assert "javascript" in worker.headers["content-type"]
  assert "no-store" in worker.headers["cache-control"]
  assert "not-for-offline" not in worker.text
  assert app.APP_VERSION in worker.text
  assert client.get("/snapshot").status_code == 401
  run_js("pwa_worker.cjs", worker.text, "enabled" if battery else "disabled")
