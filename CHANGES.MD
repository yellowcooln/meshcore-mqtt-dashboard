# Changes

## v1.4.1 - Unreleased

- Compare raw frame checks per upload in Traffic, including Group Data, encrypted Path, multipart ACKs and malformed paths. Unique packet counts remain separate.
- Fix Battery Info decoding for transport routes and reject invalid paths and non-text frames.
- Update the MeshCore packet decoder used by Battery Info from 0.3.0 to 0.4.0.
- Update FastAPI to 0.170.8, Uvicorn to 0.58.0, HTTPX2 to 2.18.4 and AnyIO to 4.17.0.

## v1.4.0.1 - 2026-12-16

- Fix a dashboard stuck on “Connecting…” after an upgrade when the browser reuses an older `live-ui.js`. Dashboard, Traffic, Neighbors and Battery Info now load release-specific JavaScript and CSS from a fresh page on each visit.

## v1.4.0 - 2026-12-16

### Traffic and Neighbors

- Compare traffic over 5 minutes, 15 minutes, 1 hour, 6 hours, 12 hours or 24 hours, subject to packet retention. Select a chart interval or burst to inspect packet classes, directions and paginated observations.
- Separate unique packets, repeat observations and packets heard by multiple receivers. Top Observers ranks uploads. Top Originators credits verified signed adverts, not the station that uploaded them.
- Pan, zoom and focus the Neighbors graph. Filter by flood scope and discovery status, switch between SNR, discovery and RF age, and compare reciprocal reports and shared neighbors.
- Review neighbor additions, omissions, scope changes, counts and SNR over time. `NEIGHBOR_HISTORY_SECONDS` defaults to seven days, independent of packet retention. Recent saved snapshots seed the first baseline.

### Dashboard and integrations

- Open nodes and packets in Beacon or CoreScope. Set `BEACON_URL` or `CORESCOPE_URL`; both default to blank. Beacon takes priority when both URLs are valid and resolves node IDs only on click.
- Select a Dashboard row to reveal the analyzer link in Node Detail. Leading emoji are spaced without changing names, search or copying.
- Show the source of each role. Use overrides, device reports, signed adverts matching the full public key or recognized software. Generic MQTT uploaders are no longer labeled as Room Servers.
- Install the dashboard on HTTPS or localhost with page shortcuts and an offline retry screen. The service worker does not cache telemetry.
- Use `DASH_LOGO_URL` for installed app and Apple home-screen icons as well as the favicon. If the logo is missing or unusable, the app uses the bundled icons.

### Reliability and performance

- Reconnect live pages automatically and recover missed updates with a fresh snapshot. Send only the updates each page needs, batch Traffic events and isolate slow viewers. Existing `/ws` clients keep the original format.
- Expire stale message rates and online counts when MQTT goes quiet. Include the current partial interval after reconnecting. Improve chart headers and observer rankings on narrow screens.
- Keep Battery Info reports for their own retention period. Recover missing reports from retained packets where possible, refresh on arrival and keep the last good view during a temporary fetch failure.
- Batch SQLite writes and reuse a background Node.js battery decoder. Both drain on graceful shutdown. Add a local benchmark and a public `/health` readiness endpoint covering MQTT, live updates, storage, indexing and decoding.

### Runtime and maintenance

- Update Python `3.15.2` → `3.15.3`, Node.js LTS `24.22.3` → `24.24.0`, FastAPI `0.165.0` → `0.168.1`, Uvicorn `0.55.0` → `0.57.0` and pip `26.3` → `26.3.1`. Pin AnyIO `4.16.0` and include `cryptography` `51.0.1` and HTTPX2 `2.18.1` at runtime.
- Refresh Docker base images and apply Debian updates during builds. Run the supported-version dependency checks against `dev` every weekday, including the pip installer pin.

### Upgrading from v1.3.6

- Keep your `.env`, Compose file and persistent `data/` directory. Back up the stopped service's data before upgrading. Allow disk space for the new SQLite tables and time for the traffic index to catch up. See [Updates and backups](./docs.md#updates-and-backups).
- Enable neighbor uploads in your MQTT uploader to populate Neighbors. Packet uploads alone are not enough. Firmware or uploader updates may be needed; openHop Repeater supports neighbor uploads.
- `DASH_API_TOKEN` does not make the dashboard private. Pages, WebSockets and browser-facing analytics remain public. See [API access and privacy](./docs.md#api-access-and-privacy).

## v1.3.6 - 2026-11-30
- Updated FastAPI from `0.162.2` to `0.165.0` and Uvicorn from `0.54.0` to `0.55.0`, including current HTTP/WebSocket fixes and explicit Python 3.15 support in Uvicorn.
- Updated development HTTPX2 from `2.16.0` to `2.17.0`, with its matching HTTPcore2 dependency.
- Updated the Node 24 LTS container and local development version to `24.22.3`, retaining Python `3.15.2` and Debian trixie.
- Refreshed the README with a prebuilt-image-first Docker quick start, a current dashboard screenshot, navigation links, and clearer configuration and public API/WebSocket access guidance.
- Expanded the setup and operations guide for MQTT connections, neighbor uploads, battery telemetry, branding, persistence, upgrades, and troubleshooting.
- Added an About these projects note with an optional support link.
- Added the GPL-3.0-only license and aligned the README and npm package metadata.

## v1.3.5.1 - 2026-11-10
- Fixed retained neighbors-topic deletions leaving stale topology when live MQTT delivery clears the retain flag; removed observers are cleared from memory, SQLite, and connected clients.
- Preserved other observers and normal packet ingestion when handling repeated deletions.

## v1.3.5 - 2026-11-09
- Unified all pages with the Neighbors layout, shared light/dark themes, and responsive styling.
- Replaced repeated full-history traffic scans with incremental summaries while preserving retained history, deduplication, and chart calculations.
- Added lightweight initial dashboard and Neighbors streams for faster page loading without changing existing API snapshot behavior.
- Batched live screen updates, reused node rows, and added stable name sorting with a most-recent option to prevent constant reshuffling.
- Kept processing traffic in background tabs and refreshed the latest state on return without replaying intermediate redraws.
- Simplified the README around setup, configuration, features, and API access.
- Added a live `/neighbors` topology page with an observer-to-neighbor graph, synchronized filters, link table, and selection details.
- Added validated ingestion for MeshCore `*/neighbors` MQTT snapshots, including SNR, last-heard age, discovery status, and flood scopes.
- Persisted the latest neighbor snapshot per observer in SQLite and exposed normalized topology data through `/neighbors/data` and websocket updates.
- Anchored retained neighbor ages to firmware report timestamps, rejected topic/payload identity mismatches, ignored out-of-order reports, and removed topology state when retained topics are deleted.
- Kept neighbor persistence active when packet history is disabled, kept zero-neighbor observers visible, and added bounded websocket reconnection for the live topology page.
- Added collision-aware graph positioning so unrelated nodes and labels do not overlap neighbor edges.
- Updated FastAPI to `0.162.2`, Paho MQTT to `2.2.0`, and pytest to `9.2.0` while preserving MQTT Neighbors support.
- Updated the container and CI to stable Python `3.15.2` and Node `24.22.2` LTS, retaining the Debian trixie runtime.

## v1.3.4 - 2026-10-25
- Updated FastAPI and Uvicorn with fresh compatible Python dependencies while preserving the dashboard, retained traffic and battery telemetry interfaces.
- Moved the container to Python 3.15.1 and official Node 24 LTS instead of the distribution's obsolete Node 20, with npm kept out of the production image.
- Updated development cryptography to include the certificate-validation and PKCS#7 security fixes, and moved the current Starlette test client to HTTPX2.
- Added production-image checks for HTTP/API protection, WebSockets, encrypted battery decoding and SQLite persistence across restart.
- Refreshed GitHub Actions and moved Docker builds to GitHub-hosted Ubuntu while retaining amd64/arm64 images and build-only pull requests.
- Added weekly dependency monitoring for Python, npm, container bases and workflow actions, with deliberate review required for future Node-major migrations.

## v1.3.3 - 2026-06-10
- Synced the `dev` branch with `main` while preserving the self-hosted Docker publish runner workflow change.
- Hardened the dashboard against CVE-2026-45323-style stored XSS by auditing untrusted MeshCore/MQTT render paths and escaping the remaining battery chart title HTML interpolation.
- Added regression coverage for untrusted dashboard metadata, MeshCore node fields, retained traffic talkers, and decoded battery sender/message fields.
- Updated non-major Python dependencies: FastAPI `0.136.3`, Uvicorn `0.49.0`, and HTTPX `0.28.1`.
- Added Docker image build validation on pull requests targeting `main` without pushing images or requiring Docker Hub secrets.
- Restored Docker image workflow runs on `dev` pushes while keeping the self-hosted Linux x64 runner configuration.

## v1.3.2 - 2026-05-08
- Reduced idle CPU work in the MQTT hot path.
- Skip the battery decode path entirely when `BATTERYINFO_ENABLED=false`.
- Skip websocket stats, traffic summary building, and broadcast queue work when no dashboard clients are connected.
- Enabled SQLite `WAL` mode with `NORMAL` sync and in-memory temp storage for the write-heavy packet database path.
- Added regression coverage for the disabled battery path and no-client websocket fast path.
- Documented the published Docker Hub image `yellowcooln/meshcore-mqtt-dashboard` and its GitHub Actions publish workflow.

## v1.3.1 - 2026-03-29
- Added an optional public `/batteryinfo` page for decoded channel telemetry charts and recent battery reports.
- Added `batteryinfo_events` SQLite persistence so battery telemetry is backfilled from retained packets and stays fast on reload.
- Added battery feature env controls for enable/disable, channel name, channel name visibility, channel key, and a separate battery retention window.
- Set battery info to default off in `.env.example` so fresh deploys do not expose the page unless configured.
- Switched the battery decoder dependency to the official `@michaelhart/meshcore-decoder` package.

## v1.3.0 - 2026-03-24
- Added a dedicated public `/traffic` page for retained packet analysis.
- Added retained traffic charts, top talkers, and burst bins backed by SQLite history.
- Persisted traffic history in `traffic_events` and rebuild it from `packets` when needed.
- Added payload-based role inference from `/status` and `/internal` metadata before name fallback.
- Ignored retained `*/internal` MQTT messages for node presence so startup replay does not create ghost online nodes.
- Added a startup console log that prints the running app version on launch.
- Added regression tests for retained `/internal` presence handling and payload-based role inference.

## v1.2.1 - 2026-03-13
- Simplified `docker-compose.yaml` to load container runtime vars from `.env` via `env_file`.
- Added `DASH_BROKER_HOST` so the dashboard can show a cleaner broker endpoint than the actual `MQTT_HOST`.
- Updated `DASH_BROKER_HOST` handling so values like `broker.example.net:443` are rendered exactly as provided.
- Updated docs for the broker display endpoint override.
- New env vars:
  - `DASH_BROKER_HOST`: optional broker endpoint shown in the UI only.

## v1.2.0 - 2026-03-03
- Added server-rendered share/embed metadata on `/` so previews use live config values.
- Wired `title`, `og:title`, and `twitter:title` to `DASH_TITLE`.
- Added optional favicon support via `DASH_LOGO_URL` (`.png`, `.jpg`, `.jpeg`).
- Added optional external header button controlled by env vars with URL validation.
- Added a pytest test suite (`tests/`) for API auth, index metadata/favicon rendering, and redaction behavior.
- Added GitHub Actions CI test workflow at `.github/workflows/tests.yml` for PRs and pushes.
- Updated docs to cover embeds, external link behavior, and manual verification steps.
- New env vars:
  - `DASH_LOGO_URL`: optional favicon URL/path (`.png`, `.jpg`, `.jpeg`).
  - `DASH_EXTERNAL_URL`: optional external header button URL (must be `http` or `https`).
  - `DASH_EXTERNAL_LABEL`: external header button label (default `External`).

## v1.1.0 - 2026-02-28
- Added endpoint token protection for `/snapshot`, `/stats`, and `/packets` using `DASH_API_TOKEN`.
- Kept the dashboard page (`/`) and websocket stream (`/ws`) publicly loadable for browser access.
- Added `SYS_TOPICS_ENABLED` to toggle `$SYS` subscription/processing and hide/show the `$SYS` panel in the UI.
- Added redaction of sensitive IP/MAC values from payload text/details before exposing data to UI/API.
- Preserved `client_version` dotted version strings (for example `1.0.8.0-e52c5ed`) while keeping IP/MAC redaction for sensitive fields.
- Added read-time redaction for packet history responses so older DB rows are also sanitized.
- New env vars:
  - `DASH_API_TOKEN`: token required for protected API routes when set.
  - `DASH_API_TOKEN_HEADER`: request header name for the API token (default `X-Dashboard-Token`).
  - `SYS_TOPICS_ENABLED`: enables/disables `$SYS` topic subscription and SYS panel data.

## v1 - 2026-02-21
- Baseline release at commit `bc88183` (`Merge pull request #1 from s3m1s0n1c/main`).
- Included multi-topic MQTT support from PR #1 and associated README updates.
