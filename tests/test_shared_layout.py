from html.parser import HTMLParser

import app as dashboard_app
import pytest


class PageShell(HTMLParser):
  def __init__(self):
    super().__init__()
    self.stylesheets = []
    self.active_links = []

  def handle_starttag(self, tag, attrs):
    attrs = dict(attrs)
    if tag == "link" and attrs.get("rel") == "stylesheet":
      self.stylesheets.append(attrs.get("href"))
    if tag == "a" and attrs.get("data-active") == "true":
      self.active_links.append(attrs.get("href"))


@pytest.mark.parametrize("route", ["/", "/traffic", "/neighbors", "/batteryinfo"])
def test_pages_share_neighbors_styles_and_active_navigation(client, monkeypatch, route):
  monkeypatch.setattr(dashboard_app, "BATTERYINFO_ENABLED", True)
  response = client.get(route)
  assert response.status_code == 200
  shell = PageShell()
  shell.feed(response.text)
  assert "/static/dashboard.css" in shell.stylesheets
  assert shell.active_links == [route]
  css = client.get("/static/dashboard.css")
  assert css.status_code == 200
  assert "--bg: #09111b" in css.text
  assert "--bg: #eef3f8" in css.text


def test_discovery_filter_fits_its_label_and_stacks_on_phones(client):
  html = client.get("/neighbors").text
  assert 'id="status-filter"' in html and 'All discovery states' in html
  # The discovery select needs intrinsic width including its native arrow.
  assert ".toolbar select:where(#status-filter) { flex-basis: max-content; }" in html
  mobile = html.split("@media (max-width: 640px)", 1)[1].split("</style>", 1)[0]
  assert ".toolbar input, .toolbar select { flex: 1 1 auto; width: 100%; }" in mobile


def test_long_top_talkers_can_wrap_in_their_own_column(client):
  html = client.get("/traffic").text
  assert 'class="mini-list" id="talkers-list"' in html
  assert 'class="mini-title"' in html and 'class="mini-value"' in html
  def style(selector):
    return html.split(selector + " {", 1)[1].split("}", 1)[0]
  assert "grid-template-columns: minmax(0, 1fr)" in style(".mini-list")
  assert "flex-wrap: wrap" in style(".mini-top")
  assert "overflow-wrap: anywhere" in style(".mini-title")
  assert "min-width: 0" in style(".mini-row")
  tablet = html.split("@media (max-width: 980px)", 1)[1].split("@media", 1)[0]
  assert "flex-direction: column" in tablet.split(".panel-head {", 1)[-1].split("}", 1)[0]
