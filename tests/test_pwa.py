import re
import struct
import subprocess
from pathlib import Path

import app
import pytest


@pytest.mark.parametrize("battery", [False, True])
def test_manifest_uses_public_branding_and_enabled_pages(client, monkeypatch, battery):
  monkeypatch.setattr(app, "BATTERYINFO_ENABLED", battery)
  monkeypatch.setattr(app, "DASH_TITLE", 'North & West "Mesh"')
  monkeypatch.setattr(app, "DASH_API_TOKEN", "private-token")
  monkeypatch.setattr(app, "DASH_LOGO_URL", "https://example.org/logo.jpg")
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
