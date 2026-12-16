<h1 align="center">MeshCore MQTT Dashboard</h1>

<p align="center">
  Live MeshCore node activity, neighbor topology, and traffic analysis.<br />
  Self-hosted, with real-time updates from your MQTT broker.
</p>

<p align="center">
  <a href="https://github.com/yellowcooln/meshcore-mqtt-dashboard/releases"><img src="https://img.shields.io/github/v/release/yellowcooln/meshcore-mqtt-dashboard?style=flat&amp;color=0f766e" alt="Latest release" /></a>
  <a href="https://github.com/yellowcooln/meshcore-mqtt-dashboard/actions/workflows/tests.yml?query=branch%3Amain"><img src="https://img.shields.io/github/actions/workflow/status/yellowcooln/meshcore-mqtt-dashboard/tests.yml?branch=main&amp;style=flat&amp;label=tests" alt="Tests on main" /></a>
  <a href="https://github.com/yellowcooln/meshcore-mqtt-dashboard/actions/workflows/docker-publish.yml?query=branch%3Amain"><img src="https://img.shields.io/github/actions/workflow/status/yellowcooln/meshcore-mqtt-dashboard/docker-publish.yml?branch=main&amp;style=flat&amp;label=docker%20build" alt="Docker build on main" /></a>
  <a href="https://hub.docker.com/r/yellowcooln/meshcore-mqtt-dashboard"><img src="https://img.shields.io/docker/pulls/yellowcooln/meshcore-mqtt-dashboard?style=flat&amp;logo=docker&amp;logoColor=white" alt="Docker pulls" /></a>
</p>

<p align="center">
  <a href="https://mcmqttdashboard.bostonme.sh/">Live demo</a> &middot;
  <a href="#quick-start">Quick start</a> &middot;
  <a href="./docs.md">Documentation</a> &middot;
  <a href="#configuration">Configuration</a> &middot;
  <a href="./CHANGES.MD">Changelog</a> &middot;
  <a href="https://github.com/yellowcooln/meshcore-mqtt-dashboard/issues">Report an issue</a>
</p>

![Boston MeshCore MQTT Dashboard showing online nodes, traffic metrics, and node details](./docs/boston-example.png)

<p align="center"><em>A look at the Boston Mesh deployment. Connect your own broker and customize the dashboard for your mesh.</em></p>

## Features

- **Dashboard:** online nodes, device roles, packet inspection, and optional broker `$SYS` telemetry.
- **Traffic:** [compare time windows](./docs.md#traffic-insights), inspect chart intervals, and distinguish reporting observers from verified advert originators.
- **Neighbors:** focus the interactive topology on a repeater and compare reception, [SNR trends and report changes](./docs.md#neighbor-reports).
- **Battery Info:** optional decoded telemetry from a configured channel, refreshed as reports arrive.
- Shared light/dark themes, mobile layouts and [app installation](./docs.md#install-the-dashboard) on HTTPS or localhost.

## Quick start

### Run the prebuilt Docker image

Prebuilt images are available on [Docker Hub](https://hub.docker.com/r/yellowcooln/meshcore-mqtt-dashboard)—no local build required:

- **`yellowcooln/meshcore-mqtt-dashboard:latest`** — production image from `main`.
- **`yellowcooln/meshcore-mqtt-dashboard:dev`** — development image from `dev`.

Install Docker with the Compose plugin, then download the configuration template into a new directory:

```bash
mkdir meshcore-mqtt-dashboard
cd meshcore-mqtt-dashboard
curl -fsSL https://raw.githubusercontent.com/yellowcooln/meshcore-mqtt-dashboard/main/.env.example -o .env
```

Edit `.env` with your broker address, credentials, and topics. `MQTT_HOST` must be reachable from the container; `localhost` refers to the container itself.

Create `docker-compose.yaml` alongside `.env`:

```yaml
services:
  mqtt-dashboard:
    image: yellowcooln/meshcore-mqtt-dashboard:latest
    ports:
      - "${WEB_PORT:-8081}:8081"
    env_file:
      - .env
    volumes:
      - ./data:/data
    restart: unless-stopped
```

Pull the image and start the dashboard:

```bash
docker compose pull
docker compose up -d
```

Open **http://localhost:8081**, or use your server's address and configured `WEB_PORT`. Keep the `./data` directory when updating; it holds persisted history and neighbor snapshots.

### Build from source instead

For local changes, clone the repository and use its included build-based Compose file:

```bash
git clone https://github.com/yellowcooln/meshcore-mqtt-dashboard
cd meshcore-mqtt-dashboard
cp .env.example .env
```

Configure `.env` as above, then build and start:

```bash
docker compose up -d --build
```

The dashboard is available at the same address and port described above.

## Configuration

Settings are loaded from `.env`. See [`.env.example`](./.env.example) for the complete list and the [setup and operations guide](./docs.md) for broker connections, neighbor uploads, battery telemetry, updates, and troubleshooting.

| Setting | Purpose |
| --- | --- |
| `MQTT_HOST`, `MQTT_PORT` | Broker connection address. |
| `MQTT_USERNAME`, `MQTT_PASSWORD` | Broker credentials, when required. |
| `MQTT_TOPIC` | Topic subscription; comma-separated topics are supported. |
| `MQTT_TRANSPORT`, `MQTT_WS_PATH` | TCP or WebSocket transport and WebSocket path. |
| `MQTT_TLS`, `MQTT_CA_CERT` | TLS connection settings. |
| `WEB_PORT`, `DASH_TITLE` | Web port and dashboard title. |
| `DASH_LOGO_URL` | Optional [favicon and installed app logo](./docs.md#branding-and-links). The app falls back to the bundled icons. |
| `DASH_BROKER_HOST` | Display-only broker label; does not change the connection address. |
| `BEACON_URL`, `CORESCOPE_URL` | Optional [node and packet links](./docs.md#node-analyzer-links). Set one public site root. Beacon takes priority if both are valid. |
| `SYS_TOPICS_ENABLED` | Show or hide broker `$SYS` telemetry. |
| `NEIGHBOR_HISTORY_SECONDS` | Neighbor history independent of the packet window. Defaults to 7 days. Zero clears trend history. |
| `PACKET_RETENTION_SECONDS` | Packet history retention, capped at 24 hours. |
| `DASH_API_TOKEN` | Optional protection for the HTTP data endpoints below. |
| `BATTERYINFO_ENABLED` | Enable Battery Info; disabled by default. |

Battery decoding also requires `BATTERYINFO_CHANNEL_NAME` and `BATTERYINFO_CHANNEL_KEY`. Battery history has its own retention setting, `BATTERYINFO_RETENTION_SECONDS`.

The `./data` volume stores packet history and the latest neighbor snapshots across restarts. Keep it when updating. Node presence repopulates from fresh MQTT traffic after a restart.

## Pages and API

| Path | Description |
| --- | --- |
| `/` | Node dashboard. |
| `/traffic` | Traffic analysis. |
| `/neighbors` | Neighbor graph and link table. |
| `/batteryinfo` | Battery telemetry, when enabled. |
| `/ws` | Public live WebSocket stream. Built-in pages reconnect automatically. |
| `/health` | Public service readiness and worker status (200 when ready, 503 when degraded). |
| `/snapshot`, `/stats`, `/packets`, `/neighbors/data` | HTTP data endpoints. |

When `DASH_API_TOKEN` is set, the four HTTP data endpoints in the last row require an `X-Dashboard-Token` header, an `Authorization: Bearer <token>` header, or a `?token=<token>` query parameter. The token header name can be changed with `DASH_API_TOKEN_HEADER`.

**The pages, WebSocket stream and [browser-facing traffic and history data](./docs.md#api-access-and-privacy) remain public**, including neighbor topology. The API token does not make the dashboard private.

## Development

From the repository root:

```bash
pip install -r requirements-dev.txt
npm ci --prefix backend
pytest -q
```

Node.js is needed for decoder tests. Rebuild the local application with `docker compose up -d --build`.

## License

Copyright (c) 2026 yellowcooln and contributors.

Licensed under the [GNU General Public License version 3 only](./LICENSE) (`GPL-3.0-only`). You may use, modify, and redistribute this software under its terms. Distributed modified versions must be licensed under GPL version 3 and include the corresponding source as required by the license. This software comes without warranty.

Third-party dependencies and assets retain their own licenses and notices.

## About these projects

I build these projects with the help of AI when I see a need for software I want to use myself. The goal is to make something useful, run it on my own systems, and share it with anyone else who might find it helpful.

This is something I do for fun, in my free time outside of work and family. If you find these tools useful and would like to support the time that goes into them, a little support on [Ko-fi](https://ko-fi.com/yellowcooln) is always appreciated. No pressure. Using the software, reporting bugs, and contributing ideas helps too.

## Star History

<a href="https://www.star-history.com/?repos=yellowcooln%2Fmeshcore-mqtt-dashboard&type=date&legend=top-left">
 <picture>
   <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=yellowcooln/meshcore-mqtt-dashboard&type=date&theme=dark&legend=top-left" />
   <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/chart?repos=yellowcooln/meshcore-mqtt-dashboard&type=date&legend=top-left" />
   <img alt="Star History Chart" src="https://api.star-history.com/chart?repos=yellowcooln/meshcore-mqtt-dashboard&type=date&legend=top-left" />
 </picture>
</a>
