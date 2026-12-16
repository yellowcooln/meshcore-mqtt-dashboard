"""Node link configuration and isolated Beacon navigation tests."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import threading

import pytest

import app
import analyzer


KEY = "ab" * 32
NODE = "11111111-2222-4333-8444-555555555555"


@pytest.mark.parametrize("beacon,core,provider,base", [
  ("", "", "", ""),
  ("", "  https://example.org/region/// ", "CoreScope", "https://example.org/region/#/nodes/"),
  ("", "https://example.org/#/", "CoreScope", "https://example.org/#/nodes/"),
  ("http://localhost:8100/beacon/", "", "Beacon", "/beacon/node/"),
  ("https://example.org/", "https://another.example", "Beacon", "/beacon/node/"),
  ("invalid", "https://another.example", "CoreScope", "https://another.example/#/nodes/"),
])
def test_page_provider(client, monkeypatch, beacon, core, provider, base):
  monkeypatch.setenv("BEACON_URL", beacon)
  monkeypatch.setenv("CORESCOPE_URL", core)
  for path in ("/", "/neighbors", "/traffic"):
    html = client.get(path).text
    assert f'data-analyzer="{provider}"' in html
    assert f'data-node-base="{base}"' in html
    assert "__NODE_BASE__" not in html
    if provider == "Beacon":
      assert "another.example" not in html


@pytest.mark.parametrize("bad", [
  "javascript:alert(1)", "//example.org", "https://name:secret@example.org",
  "https://example.org/?token=secret", "https://host:99999", "https://[::bad",
  "https://example.org/#/nodes/test", "https://bad host", "https://example.org/\\evil",
  "https://{{BEACON_URL}}", 'https://example.org/"x', "http://example.org/../admin",
])
def test_invalid_roots_do_not_link_or_leak(client, monkeypatch, bad):
  monkeypatch.setenv("BEACON_URL", bad)
  monkeypatch.setenv("CORESCOPE_URL", bad)
  html = client.get("/").text
  assert 'data-analyzer=""' in html and 'data-node-base=""' in html
  assert "secret" not in html


@contextmanager
def beacon(monkeypatch, payload, status=200):
  calls = []
  class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
      pass

    def do_GET(self):
      calls.append((self.path, self.headers))
      self.send_response(status)
      if status == 302:
        self.send_header("Location", "/not-an-api")
      self.send_header("Content-Type", "application/json")
      self.end_headers()
      self.wfile.write(payload if isinstance(payload, bytes) else json.dumps(payload).encode())

  with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
    root = f"http://127.0.0.1:{server.server_port}/region"
    monkeypatch.setenv("BEACON_URL", root + "/")
    worker = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
    worker.start()
    try:
      yield root, calls
    finally:
      server.shutdown()
      worker.join(timeout=2)


def test_beacon_exact_key_only_on_navigation(client, monkeypatch):
  monkeypatch.setenv("CORESCOPE_URL", "https://alternative.example/")
  monkeypatch.setattr(app, "DASH_API_TOKEN", "not-a-browser-secret")
  page = {"items": [{"publicKey": KEY.upper(), "id": NODE}], "hasMore": False}
  with beacon(monkeypatch, page) as (base, calls):
    for route in ("/", "/traffic", "/neighbors"):
      assert 'data-analyzer="Beacon"' in client.get(route).text
    for key in ("ab", "z" * 64, "0" * 63, KEY + "0", "aa%20%20" + "b" * 60):
      assert client.get("/beacon/node/" + key).status_code == 400
    assert calls == []
    client.cookies.set("session", "private")
    response = client.get(f"/beacon/node/{KEY.upper()}?token=private&url=https://elsewhere.invalid",
                          headers={"Authorization": "Bearer private"}, follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"] == f"{base}/?tab=Nodes&node={NODE}"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["cache-control"] == "no-store"
    (path, headers), = calls
    assert path == f"/region/api/v1/nodes?pubkey={KEY}&limit=1"
    assert all(h not in headers for h in ("Authorization", "Cookie", "Referer"))


@pytest.mark.parametrize("payload,upstream,expected", [
  ({"items": [], "hasMore": False}, 200, 404),
  ({"items": [{"publicKey": "0" * 64, "id": NODE}], "hasMore": False}, 200, 502),
  ({"items": [{"publicKey": KEY, "id": "bad"}], "hasMore": False}, 200, 502),
  ({"items": [{"publicKey": KEY, "id": NODE}], "hasMore": True}, 200, 502),
  ({"items": [{"publicKey": KEY, "id": NODE}] * 2, "hasMore": False}, 200, 502),
  (b"<html>interstitial</html>", 200, 502),
  (b" " * 65536 + b'{"items":[],"hasMore":false}', 200, 502),
  ({}, 302, 502), ({}, 429, 502),
])
def test_beacon_never_guesses_or_follows_redirects(client, monkeypatch, payload, upstream, expected):
  with beacon(monkeypatch, payload, upstream) as (base, calls):
    res = client.get("/beacon/node/" + KEY, follow_redirects=False)
    assert res.status_code == expected
    assert not res.headers.get("location") and len(calls) == 1
    assert base not in res.text


def test_disabled_beacon_route(client, monkeypatch):
  monkeypatch.delenv("BEACON_URL", raising=False)
  monkeypatch.setenv("CORESCOPE_URL", "https://example.org")
  assert client.get("/beacon/node/" + KEY, follow_redirects=False).status_code == 404


def test_beacon_capacity_and_deadline(client, monkeypatch):
  monkeypatch.setenv("BEACON_URL", "https://example.invalid/")
  monkeypatch.setattr(analyzer, "_SLOTS", threading.BoundedSemaphore(1))
  with analyzer._SLOTS:
    assert client.get("/beacon/node/" + KEY).status_code == 503
  async def timeout(*args):
    raise TimeoutError
  monkeypatch.setattr(analyzer, "_lookup", timeout)
  for _ in range(2):
    assert client.get("/beacon/node/" + KEY).status_code == 502


@pytest.mark.parametrize("env,base", [
  ("BEACON_URL", "/beacon/node/"),
  ("CORESCOPE_URL", "https://example.org/site/#/nodes/"),
  ("", ""),
])
def test_browser_links_use_only_full_keys(client, monkeypatch, env, base):
  monkeypatch.delenv("BEACON_URL", raising=False)
  monkeypatch.delenv("CORESCOPE_URL", raising=False)
  if env:
    monkeypatch.setenv(env, "https://example.org/site/")
  fixture = {"html": client.get("/").text, "shared": client.get("/static/live-ui.js").text,
             "expected": base, "key": KEY, "page": "dashboard", "trafficHtml": client.get("/traffic").text}
  harness = Path(__file__).with_name("live_ui_harness.cjs")
  result = subprocess.run(["node", str(harness), "analyzer"], input=json.dumps(fixture),
                          text=True, capture_output=True, timeout=10)
  assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("env,base", [
  ("BEACON_URL", "/beacon/node/"),
  ("CORESCOPE_URL", "https://example.org/site/#/nodes/"),
  ("", ""),
])
@pytest.mark.parametrize("page", ["neighbors", "traffic"])
def test_node_link_surfaces(client, monkeypatch, env, base, page):
  monkeypatch.delenv("BEACON_URL", raising=False)
  monkeypatch.delenv("CORESCOPE_URL", raising=False)
  if env:
    monkeypatch.setenv(env, "https://example.org/site/")
  peer = "cd" * 32
  if page == "neighbors":
    row = app._normalize_neighbors_snapshot(f"meshcore/TEST/{KEY}/neighbors", {
      "origin": "North", "origin_id": KEY, "neighbors": [
        {"pubkey": peer, "snr": 4.5, "heard_secs_ago": 60, "status": "timeout"},
      ]}, 1710000301.125)
    app.neighbor_snapshots[KEY] = row
    snapshot = {"neighbors": app._build_neighbors_topology()}
  else:
    traffic = app._build_traffic(1710000301.125)
    traffic["top_talkers"] = [
      {"node_id": KEY.upper(), "name": '<img src=x onerror="fail()">', "packets": 10},
      {"node_id": KEY[:6], "name": KEY, "packets": 3},
      {"topic": "meshcore/TEST/" + KEY + "/packets", "packets": 1},
    ]
    snapshot = {"traffic": traffic}
  fixture = {"html": client.get("/" + page).text, "shared": client.get("/static/live-ui.js").text,
             "expected": base, "key": KEY, "page": page, "snapshot": snapshot}
  harness = Path(__file__).with_name("live_ui_harness.cjs")
  result = subprocess.run(["node", str(harness), "surfaces"], input=json.dumps(fixture),
                          text=True, capture_output=True, timeout=10)
  assert result.returncode == 0, result.stdout + result.stderr
