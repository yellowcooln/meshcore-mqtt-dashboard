# MeshCore MQTT Dashboard Guide

Setup, configuration, and day-to-day operation for the MeshCore MQTT Dashboard.
For the project overview and installation commands, start with the [README](./README.md#quick-start).
For release changes, see [CHANGES.MD](./CHANGES.MD).

## Contents

- [Installation options](#installation-options)
- [Connect your MQTT broker](#connect-your-mqtt-broker)
- [Dashboard pages](#dashboard-pages)
- [Install the dashboard](#install-the-dashboard)
- [Traffic insights](#traffic-insights)
- [Neighbor reports](#neighbor-reports)
- [Battery telemetry](#battery-telemetry)
- [Branding and links](#branding-and-links)
- [Node analyzer links](#node-analyzer-links)
- [API access and privacy](#api-access-and-privacy)
- [Storage and retention](#storage-and-retention)
- [Updates and backups](#updates-and-backups)
- [Troubleshooting](#troubleshooting)
- [Development and project layout](#development-and-project-layout)

## Installation options

Docker Compose is the simplest way to run the dashboard. The README includes a
complete [prebuilt-image quick start](./README.md#run-the-prebuilt-docker-image)
and a separate [source-build option](./README.md#build-from-source-instead).

| Image tag | Source | Intended use |
| --- | --- | --- |
| `yellowcooln/meshcore-mqtt-dashboard:latest` | `main` | Production releases/builds. |
| `yellowcooln/meshcore-mqtt-dashboard:dev` | `dev` | Development builds; may include unreleased changes. |

Both methods load configuration from `.env` and mount `./data` at `/data`.
The default web address is `http://localhost:8081`; remote clients should use
the server's hostname or IP address. `WEB_PORT` changes the published host port,
not the container's internal port `8081`.

Keep `.env` private. When updating an existing installation, do not overwrite it
with a fresh copy of the template.

## Connect your MQTT broker

The [`.env.example`](./.env.example) file lists the available settings. Configure
the broker and subscriptions before starting the dashboard.

| Setting | Purpose |
| --- | --- |
| `MQTT_HOST`, `MQTT_PORT` | Broker hostname/IP and listener port. |
| `MQTT_USERNAME`, `MQTT_PASSWORD` | Broker credentials, if required. |
| `MQTT_CLIENT_ID` | Optional explicit MQTT client ID; use a unique value per instance. |
| `MQTT_TRANSPORT` | `tcp` or `websockets`. |
| `MQTT_WS_PATH` | Broker's WebSocket endpoint, commonly `/mqtt`. |
| `MQTT_TLS` | Enable TLS for the selected transport. |
| `MQTT_CA_CERT` | Optional trusted CA file, at a path readable inside the container. |
| `MQTT_TLS_INSECURE` | Disable certificate verification; leave `false` for normal use. |
| `MQTT_TOPIC` | One subscription or several comma-separated subscriptions. |

Example for a broker with an authenticated TLS WebSocket listener:

```env
MQTT_HOST=mqtt.example.com
MQTT_PORT=443
MQTT_TRANSPORT=websockets
MQTT_WS_PATH=/mqtt
MQTT_TLS=true
MQTT_TLS_INSECURE=false
MQTT_USERNAME=your-subscriber-name
MQTT_PASSWORD=replace-with-your-password
MQTT_TOPIC=meshcore/#
```

The port, path, and credentials must match your broker; port `443` is only an
example. For plain TCP, select the broker's TCP listener and set TLS according
to that listener's configuration.

**Container networking:** `MQTT_HOST=localhost` points at the dashboard container,
not your Docker host. Use a reachable LAN hostname/IP, or the broker's service
name on a shared Docker network. A hostname alone does not join two separate
Compose networks.

If using a custom CA, mount it read-only and set `MQTT_CA_CERT` to the container
path. Disabling verification keeps encryption but removes broker identity
verification; it is not a substitute for configuring a trusted certificate.

### Broker telemetry and optional authentication headers

- `SYS_TOPICS_ENABLED=true` subscribes to broker `$SYS` telemetry when available.
  The broker must publish it and permit your subscriber to read it.
- `.env.example` uses `MQTT_SYS_TOPIC=$$SYS/#` to preserve the literal `$SYS/#`
  through Compose interpolation.
- `SYS_TOPICS_LIMIT` bounds the stored `$SYS` entries.
- `MQTT_AUTH_TOKEN`, `MQTT_AUTH_TOKEN_HEADER`, and `MQTT_AUTH_TOKEN_SCHEME`
  configure an optional WebSocket request authentication header. They do not
  replace MQTT username/password authentication on a TCP listener.

## Dashboard pages

| Path | What it shows |
| --- | --- |
| `/` | Node presence, roles, last-seen times, packet details, and broker telemetry. |
| `/traffic` | Route and payload mix, reporting observers, verified originators and interval analysis. |
| `/neighbors` | Observer-reported neighbor topology, signal quality, scopes, and link table. |
| `/batteryinfo` | Optional decoded channel telemetry; returns 404 while disabled. |

Pages share light/dark themes and responsive layouts. The theme preference is
saved in browser local storage. Node sorting supports a stable online/name view
and a most-recent view; live display batching does not discard incoming packets.

Node presence is separate from persisted history. Fresh MQTT messages repopulate
the live node list after a restart. Retained `*/internal` messages do not create
live presence. `MQTT_ONLINE_SECONDS` controls online age, while
`NODE_PURGE_SECONDS` controls removal from the in-memory list. The supplied env
template uses `300` and `600` seconds respectively; the code's fallback for an
unset `NODE_PURGE_SECONDS` is `3600`.

Select a row in **Nodes** to open **Node Detail**. The list never opens an
external site. With a configured analyzer, the full public key in the detail
panel is the link. You can also focus a row and press Enter or Space.

**Role** and **Role Source** distinguish the radio from its MQTT uploader.
The first available source wins:

1. A manual `ROLE_OVERRIDES_FILE` entry for the node ID.
2. A recognized role from the device's own status, state, telemetry or info
   report (companion, repeater, room or sensor).
3. The newest valid signed MeshCore advert for that exact public key, even if
   another observer uploaded it. This does not update the signer's presence.
4. An identified openHop Repeater or pyMC Repeater software product, labeled
   as inferred. Otherwise, the role is **Unknown**.

Names, topic labels, generic bridges, MQTT clients and the repeat switch do
not establish device type. A signed advert identifies the role the node
advertised, not whether forwarding is currently enabled. Advert evidence
expires with the packet window (one hour in memory when storage is off).
At startup the dashboard rechecks up to 2,048 distinct adverts from the
newest 65,536 indexed observations. It does not reuse old role guesses.

## Install the dashboard

Use HTTPS or localhost in a supported browser. Choose **Install app** when
it appears, the browser's install menu, or **Add to Home Screen** in Safari.
A plain HTTP LAN IP still works as a website, but is not a secure context for
service workers. The app starts at `/` and uses `DASH_TITLE` and the
[configured logo](#branding-and-links). Shortcuts open Dashboard, Traffic,
Neighbors and, when enabled, Battery.

The service worker provides a static offline notice and retry link for those
page routes. It does not save dashboard pages, API responses, credentials,
packets or telemetry for offline use. Network access is required to see data.
Serve this application at the root of its own origin: `/sw.js` uses scope `/`.

## Traffic insights

Select a window, then click or tap either chart or a burst to inspect the
interval. Keyboard users can focus a chart, move between bins with the arrow
keys or Home/End and press Enter. Use **Load older observations** to page
through the interval. Its totals, packet classes and top observers cover all
pages. Time windows refresh every 15 seconds in the foreground. **Live** keeps
streaming path variants, while the adjacent reception and ranking panels use
a timestamped snapshot. Select a fixed window for hash-based packet charts.
The available periods are 5 minutes, 15 minutes, 1 hour, 6 hours, 12 hours
and 24 hours, limited by `PACKET_RETENTION_SECONDS`. The template retains
two hours by default. A comparison needs enough history for **two** equal
windows. Missing baselines are not zero. Capture gaps during broker outages
are not reconstructed. With packet retention disabled, persistent insights
are unavailable; the short live view still works.

- **Observations** count `*/packets` uploads, including RX, TX and unknown
  directions. **Top Observers** ranks those uploads, not transmissions by
  the observer. The observer comes from the reporting topic.
- **Unique** counts the first sighting of each packet type and mesh hash in
  the selected window. Different paths can carry the same packet. When the
  hash is missing, the index uses the frame payload without the variable
  route where possible, then the raw frame. Records without a usable identity
  stay separate. Repeats are additional observations, not proven retransmissions.
- **Multi-observer** counts unique packets reported as received by at least
  two different observers. The percentage uses all unique packets as the
  denominator. The average divides total observations by unique packets.
- **Top Originators** covers signed MeshCore adverts only. The dashboard checks
  the Ed25519 signature and checks any supplied full hash against the advert.
  It does not assign a sender by MQTT origin, name, path prefix or receiver ID.
- The overview groups path and trace traffic together, and direct and channel
  text together. Expand the type breakdown for individual protocol classes.
  Each chart bin counts first sightings in the window. Interval details count
  all observations in that interval, so a packet first seen earlier can
  appear again. The interval summary covers all pages, not just visible rows.

The index catches up from stored packets in the background. It uses additional
SQLite space for metadata, not another copy of each packet body. On the first
start, allow it to catch up before comparing periods. The public `/health`
field `traffic_index` reports progress and errors. A cached window can be up to
five seconds old when requested. The legacy WebSocket and `/snapshot` counts
retain their original identity rules and cumulative totals.

## Neighbor reports

**Enable neighbor uploads in the MQTT uploader.** Regular packet uploads alone
do not populate the topology. Firmware/uploader support may need updating;
neighbor uploads are available in openHop Repeater.

The dashboard consumes the latest neighbor document per observer from topics
in the form `meshcore/<region>/<observer-public-key>/neighbors`. Ensure your
`MQTT_TOPIC` subscriptions include those topics. Each document replaces that
observer's previous snapshot; an empty MQTT payload on a valid neighbor topic
removes the saved snapshot and updates connected browsers.

Snapshots persist in SQLite across restarts. The page distinguishes **snapshot
age** from **RF last-heard age**: a retained or restored report can display a
graph without representing fresh RF observations. Check source ages as well as
the MQTT connection indicator when assessing freshness.

Reported scopes describe the uploaded neighbor information; the graph should
not be treated as proof of every possible RF path or repeater membership.

Pan by dragging or using arrow keys. Zoom with the mouse wheel, pinch or
use the buttons. **Reset view** restores the full graph. Select a device and
choose **Focus selection** to dim unrelated links. Switch edge colors between
SNR, scope discovery and RF freshness, or filter the graph and table by scope.
The detail panel uses all current reports, not only the filtered rows.

**Heard by** lists observers that report the selected node. **Hears** comes
from that node's own table, if present. A reciprocal report requires both
sides. A missing table means the reverse direction is unknown. A scope query
timeout is not proof of radio failure. Compare measurement times before
using the strongest reported SNR to select a receiver.

Select a link or device and choose **View history**, or use **All reports**.
The first table is a baseline. Later reports record additions, omissions,
scope changes, count and SNR samples. An empty table is not the same as a
removed MQTT topic. The plots use report times, not time since browser load.
On upgrade, recent saved snapshots seed the baseline at their original times;
the dashboard cannot reconstruct older changes from a single snapshot.
Refresh the open history panel for new samples.

`NEIGHBOR_HISTORY_SECONDS` defaults to `604800` (7 days), capped at `2592000`
(30 days) and 250,000 event rows across observers. `0` disables collection
and clears trend history without removing the latest tables. After changing
it, recreate the service. The public `/neighbors/history` endpoint returns
up to the newest 512 events in chronological order. Optional `node` and
`peer` are full hexadecimal public keys; for a pair, `node` is the observing
side. Check `truncated`, `first_at` and `last_at` for sample coverage.

## Battery telemetry

Battery Info is disabled by default. To enable it, configure:

```env
BATTERYINFO_ENABLED=true
BATTERYINFO_CHANNEL_NAME=batteryinfo
BATTERYINFO_CHANNEL_KEY=replace-with-your-channel-key
BATTERYINFO_SHOW_CHANNEL_NAME=false
BATTERYINFO_RETENTION_SECONDS=172800
```

Use the actual channel name/key for your telemetry source, and subscribe to its
packet feed. The app uses `@michaelhart/meshcore-decoder` to decode the configured
channel; ordinary node status messages are not a substitute for that channel's
telemetry. Treat its key as a secret.

Battery history is persisted separately and can be backfilled from compatible
retained packet records. Its default retention is 48 hours, independent of the
packet-history window. Apply `.env` changes by recreating the service as described
under [Updates and backups](#updates-and-backups).

## Branding and links

| Setting | Effect |
| --- | --- |
| `DASH_TITLE` | Dashboard title and associated share metadata. |
| `DASH_BROKER_HOST` | Display-only broker label, rendered as supplied; does not change `MQTT_HOST`. |
| `DASH_LOGO_URL` | Optional favicon and installed app logo. Use a `.png`, `.jpg` or `.jpeg` image. |
| `DASH_EXTERNAL_URL` | Optional header link; only valid HTTP/HTTPS URLs are accepted. |
| `DASH_EXTERNAL_LABEL` | Header link text; defaults to `External`. |

Set `DASH_LOGO_URL=/static/logo.png` in `.env` and mount your file alongside
the existing `data` mount in the dashboard service's `volumes` list:

```yaml
- ./logo.png:/app/static/logo.png:ro
```

Alternatively, use a direct public URL such as `https://example.org/logo.jpg`.
The browser uses it for the favicon. The dashboard fetches it separately for
app icons, without credentials or redirects. Use HTTPS on HTTPS sites and
an absolute URL for assets served only by a reverse proxy. Do not put secrets
in this public setting. Recreate the service after changing `.env` or mounts.

A square image at least 512 px across works best. The dashboard fits the logo
without cropping into the Apple home-screen icon and both standard and maskable
app icons. It uses the bundled app icons if the logo is unset, missing, invalid,
over 4 MiB or 16,777,216 pixels, or the download takes more than three seconds.
It rechecks on the next icon request after five minutes (30 seconds after a
failure). An installed shortcut may keep an old icon until you remove it and
add it again.

## Node analyzer links

Set **one** public site root in `.env`. For example, to use Beacon:

```dotenv
BEACON_URL=https://beacon.example.org
CORESCOPE_URL=
```

Or use CoreScope:

```dotenv
BEACON_URL=
CORESCOPE_URL=https://scope.example.org
```

Use an absolute HTTP or HTTPS root, optionally including a deployment subpath.
Do not include credentials, a query string, or a node or API route. A trailing
slash is optional. Both settings default to blank. Invalid roots are ignored;
if both are valid, Beacon takes priority, as in Live Map. A failed Beacon
lookup does not send the key to a second provider. The separate header button
(`DASH_EXTERNAL_URL`) is unchanged. After editing `.env`, recreate the service:

```bash
docker compose up -d --force-recreate mqtt-dashboard
```

On Dashboard, select a node first, then use the public key in **Node Detail**.
In Neighbors, use either endpoint in Neighbor Links or a detail-panel key.
In Traffic, use a ranked observer or originator. Links open in a new tab.
Only complete 64-character hexadecimal public keys are linked. Short IDs,
names without a key and battery sender labels are not resolved by guesswork.
A reporting MQTT observer is not necessarily the original radio sender.

CoreScope opens `/#/nodes/<lowercase-public-key>` under the configured root.
Beacon uses an instance-specific node ID: the public dashboard navigation route
`/beacon/node/<public-key>` looks up the exact key through that site's
`api/v1/nodes` endpoint and redirects to `?tab=Nodes&node=<uuid>` only on a
unique, verified match. The dashboard container needs access to this JSON
endpoint without a browser challenge or login. Lookups are on demand, limited
to four concurrent requests, five seconds and 64 KiB per response. They do
not forward dashboard cookies or credentials. A missing record or unavailable
provider leaves the original tab running. No background node sync is required.

Traffic interval rows link reported 16-digit hexadecimal hashes to the same
provider: `?tab=Packets&hash=<hash>&analyze=1` in Beacon or `/#/packets/<hash>`
in CoreScope. Missing or malformed hashes never generate links. The dashboard
does not upload packet bodies to either provider.

## API access and privacy

`DASH_API_TOKEN` optionally protects these HTTP endpoints:

- `/snapshot`
- `/stats`
- `/packets`
- `/neighbors/data`

Send the token using `X-Dashboard-Token` (or `DASH_API_TOKEN_HEADER`), an
`Authorization: Bearer <token>` header, or `?token=<token>`. Prefer a header so
credentials do not appear in copied URLs or URL logs. With no configured token,
these endpoints are public.

**This setting does not make the dashboard private.** Pages and `/ws` stay
public, including neighbor topology delivered over WebSockets. `/traffic/packets`,
`/traffic/window`, `/traffic/interval`, `/neighbors/history` and enabled
`/batteryinfo/data` are also outside this token middleware. Put the
whole application behind an authenticated reverse proxy or restrict network
access if the deployment must be private. The proxy must support WebSocket
upgrades for `/ws`.

Example requests when no API token is configured:

```bash
curl -fsS http://localhost:8081/snapshot
curl -fsS http://localhost:8081/stats
curl -fsS 'http://localhost:8081/packets?limit=50'
curl -fsS http://localhost:8081/neighbors/data
```

`/packets` accepts `limit` from 1 to 1000 and an optional `node_id` filter.
`/traffic/packets` accepts required epoch-time `start` and `end` parameters and an
optional result limit. `/ws` supplies an initial snapshot and live updates.

`/traffic/window?seconds=300` returns a current summary, an equal-length
`previous` summary when retained, and chart data. Use `0` for all retained
history, or `300`, `900`, `3600`, `21600`, `43200`, `86400` seconds. Longer
periods are capped to retention. `/traffic/interval?start=...&end=...` accepts
Unix seconds (inclusive start, exclusive end), at most an hour apart, and a
`limit` of 1–200 (default 50). Keep the returned time bounds and pass
`before=<next_before>&through=<through>` until the cursor is null. The first
page fixes the index watermark so delayed uploads cannot change totals between pages. These new responses contain
metadata, not raw or decrypted messages. An expired interval or cursor returns
410; reopen it. Allow indexing to complete and retry a busy reader on 503.

### Connection recovery and monitoring

`/health` is public. A healthy response is HTTP 200. HTTP 503 indicates a
disconnected MQTT client, stopped network loop, unavailable broadcaster,
failed or saturated SQLite writer, failed traffic index, or an unhealthy enabled battery decoder.
Use this endpoint for readiness monitoring, not as an instruction to restart
on every broker outage. A quiet mesh alone is not a failure. Check
`mqtt.last_rx_at` (Unix seconds), `mqtt.callback_errors_total`,
`broadcaster.queue_depth`, `broadcaster.overflows_total`,
`broadcaster.send_failures_total` and `writer.queue_depth` alongside uptime.
The response contains no channel keys, broker credentials or packet bodies.

Existing WebSocket clients can continue to use `/ws`. The browser opts into
`/ws?page=dashboard&stream=2` (also `traffic`, `neighbors` or `battery` when
Battery Info is enabled). Each connection starts with a page snapshot at
revision zero. Each subsequent frame, including heartbeats, has a `base`
matching the previous `revision` and advances by one. Reconnect for a fresh
snapshot after any gap, disconnect or prolonged silence. Stream status and
MQTT connectivity are separate: an offline browser can recover without
restarting the broker. No API token is needed for browser reconnection.

Traffic batches contain an ordered `events` array and the latest summary.
`neighbors_delta` replaces complete outgoing observer lists in `upsert` and
removes IDs in `removed`. A `battery_update` is a notification to refetch
`/batteryinfo/data`, not a copy of a report. Battery Info also refreshes once
per minute and keeps the last good chart on transient failures.

Payload redaction covers recognized sensitive fields and IP/MAC patterns, while
preserving version-style `client_version` values. It is not complete
anonymization: names, public keys, topology, and other operational information
can remain visible. Review your feed and access policy before public exposure.

## Storage and retention

The standard Compose mount is `./data:/data`, with SQLite at
`/data/packets.db` (`PACKET_DB_PATH`). Keep that mount when replacing containers.

- `PACKET_RETENTION_SECONDS` defaults to `7200` (two hours) and is clamped to
  `0`–`86400` seconds. Zero disables new packet and traffic history writes.
  A background writer batches up to 128 rows at a time, normally waiting at
  most 50 ms for a batch. Queries can briefly lag live events. A full queue
  slows ingestion rather than discarding queued rows. Use graceful shutdown:
  a forced kill can lose writes that have not committed yet.
- Cleanup runs even while idle, in bounded transactions. Battery reports expire
  according to `BATTERYINFO_RETENTION_SECONDS`, not the packet cutoff. On startup
  a configured decoder checks retained packets for missing reports. Previously
  purged reports cannot be recovered without a retained source packet or backup.
- `STATS_WINDOW_SECONDS` controls short-window statistics; Traffic uses the
  retained history rather than only this short window.
- Node names are cached from saved packet records at startup, but the full live
  presence list is not restored.
- Traffic events and battery events are persisted, with backfill paths from
  retained packets when needed.
- Latest neighbor snapshots are persisted separately from packet retention.

`ROLE_OVERRIDES_FILE` defaults to `/data/device_roles.json` in the supplied env
template. Keep operator-owned files under a persistent mount.

## Updates and backups

The first v1.4.0 start adds observation and neighbor-history tables. Allow free
space for the index, its WAL and a separate backup. For a rollback, keep the
previous image digest with the matching configuration and stopped data snapshot.

Back up `.env`, your Compose file, custom mounts, and `data/` before upgrades.
For a consistent simple file backup, stop this service before copying its data,
then start it again. Preserve the entire data directory, including any SQLite
WAL/SHM files; copying only a live `packets.db` can miss pending writes.

### Published-image installations

From the directory containing your image-based Compose file:

```bash
docker compose pull mqtt-dashboard
docker compose up -d --no-build mqtt-dashboard
```

To apply `.env` edits, force recreation with the intended image already pulled:

```bash
docker compose up -d --no-build --pull never --force-recreate mqtt-dashboard
```

### Source-build installations

Update your source to the intended revision, preserving `.env`, overrides, and
data. Build first, then recreate the service:

```bash
docker compose build mqtt-dashboard
docker compose up -d --no-build --pull never --force-recreate mqtt-dashboard
```

**`docker compose restart` does not reload Compose environment-file values.**
Do not use `docker compose down -v` as an upgrade step, delete `data/`, or copy
the example env file over a working configuration.

After an upgrade, inspect logs and load the dashboard, Traffic, and Neighbors
pages. Check advancing packet activity, not only a connected indicator, and
check neighbor source ages separately. Startup logs show the app version;
compare it with the intended release in [CHANGES.MD](./CHANGES.MD).

## Troubleshooting

| Symptom | Check |
| --- | --- |
| MQTT disconnected | Host reachability from Docker, listener port, transport, TLS, credentials, and WebSocket path. |
| Connected but no nodes | Subscription topic/ACL, active uploader traffic, and whether only retained internal messages were received. |
| Missing broker telemetry | `$SYS` publication/ACL and `SYS_TOPICS_ENABLED`; node traffic can work without broker telemetry. |
| Neighbors empty | Uploader supports/enables neighbor reports and subscription includes `*/neighbors`. |
| Neighbors look old | Source snapshot timestamp and RF last-heard ages; saved/retained reports are not fresh measurements. |
| Battery page returns 404 | `BATTERYINFO_ENABLED=true`, followed by service recreation. |
| Battery page has no data | Correct channel name/key, telemetry messages, and packet subscription. |
| HTTP data endpoint returns 401 | Supply the configured API token using an accepted header. |
| Env edit has no effect | Recreate the service; a plain restart retains the old environment. |
| History missing after replacement | Original data directory is still mounted at the configured database path. |

Follow logs without rebuilding or changing the running service:

```bash
docker compose logs --tail=100 -f mqtt-dashboard
```

Do not share tokens, broker passwords, channel keys, or unreviewed raw payloads
when reporting a problem.

## Development and project layout

| Path | Responsibility |
| --- | --- |
| `backend/app.py` | FastAPI routes, MQTT lifecycle, SQLite state, decoding, and live broadcasts. |
| `backend/static/index.html` | Node dashboard. |
| `backend/static/traffic.html` | Traffic charts, rankings and interval inspection. |
| `backend/traffic_insights.py` | Background packet metadata index, windows and interval summaries. |
| `backend/neighbor_history.py` | Neighbor baselines, changes, trends and expiration. |
| `backend/live_stream.py` | Page subscriptions, flow control and stream revisions. |
| `backend/packet_writer.py` | Batched SQLite writes and expiry. |
| `backend/static/live-ui.js` | Browser stream recovery and render scheduling. |
| `backend/static/neighbors.html` | Topology graph and link table. |
| `backend/static/batteryinfo.html` | Optional decoded telemetry page. |
| `backend/static/dashboard.css` | Shared page styling. |
| `docker-compose.yaml` | Source-build Compose configuration. |
| `.env.example` | Configuration template. |
| `tests/` | Automated regression tests and runtime smoke checks. |

Run the source checks from the repository root:

```bash
pip install -r requirements-dev.txt
npm ci --prefix backend
pytest -q
```

Run `python tools/benchmark.py --packets 1000` for a synthetic local replay.
It calls the MQTT handler without connecting to a broker, uses loopback HTTP
and WebSockets, and verifies retained counts in a temporary SQLite database
on shutdown. Reported JSON sizes exclude transport compression.

Node.js is required for decoder tests. See [CONTRIBUTING.md](./CONTRIBUTING.md)
for contribution guidance. The workflow files
[tests.yml](./.github/workflows/tests.yml) and
[docker-publish.yml](./.github/workflows/docker-publish.yml) define CI and
multi-architecture Docker publication. Keep release history in
[CHANGES.MD](./CHANGES.MD); do not hard-code a second current-version value here.
