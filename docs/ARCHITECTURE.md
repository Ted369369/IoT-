# Architecture

## Layering

The backend is four layers with one-way dependencies. Nothing below the API
layer imports FastAPI, and nothing below the ingest layer imports paho-mqtt, so
each layer is testable — and usable — on its own.

```
                     ┌──────────────────────────────────────┐
                     │  aether.api        FastAPI + /ws     │
                     └───────────────┬──────────────────────┘
                                     │  Platform (composition root)
        ┌────────────────────────────┼────────────────────────────┐
        ▼                            ▼                            ▼
┌───────────────┐          ┌──────────────────┐          ┌────────────────┐
│ aether.ingest │────────▶ │  aether.rules    │────────▶ │  actions       │
│ MQTT · decode │          │  expressions     │          │  mqtt/webhook  │
└───────┬───────┘          │  engine (FSM)    │          └────────────────┘
        │                  └────────┬─────────┘
        ▼                           ▼
┌──────────────────────────────────────────────┐
│ aether.storage   SQLite (WAL) · repositories │
└──────────────────────────────────────────────┘
        ▲
        │
┌───────┴────────┐
│ aether.twin    │  scene model, shared verbatim with the browser
└────────────────┘
```

`Platform` (`backend/aether/api/platform.py`) is the only place that constructs
repositories, the engine, the dispatcher and the MQTT bridge. Tests build one
against a temp directory; production builds one at app startup.

## Data flow

1. A device publishes to `aether/dev/<id>/telemetry`.
2. `MqttBridge` hands the raw payload to `IngestService.handle_message` on the
   paho network thread.
3. `decode_payload` normalises it into a `Frame` — numeric fields become
   metrics, everything else becomes metadata.
4. `TelemetryRepository.insert` writes the raw rows and updates the minute
   rollup table in the same transaction.
5. `DeviceRepository.touch` advances `last_seen`, which is what `online` and the
   `not online` rule are derived from.
6. `RuleEngine.evaluate_device` runs every enabled rule whose `target` glob
   matches, throttled to one pass per `AETHER_RULE_MIN_INTERVAL` per device.
7. Alert transitions are persisted, dispatched to actions, published to
   `aether/sys/alerts`, and pushed to every connected dashboard.

The HTTP uplink (`POST /api/telemetry`) enters at step 4 through the exact same
`ingest_frame` call, so there is only one code path to reason about.

## Threading model

| Thread | Owns | Notes |
| ------ | ---- | ----- |
| paho network loop | MQTT I/O, decode, storage writes, rule evaluation | Started by `MqttBridge.start` |
| asyncio loop | HTTP requests, WebSocket sends | uvicorn |
| retention sweeper | Periodic `DELETE FROM telemetry` | Daemon, interval from config |
| action pool (4) | Webhook POSTs, MQTT action publishes | So a hung webhook cannot stall ingest |

SQLite is opened per thread (`Database` keeps a `threading.local` handle) with
WAL journalling, so the ingest writer and the HTTP readers do not block each
other.

Crossing from the ingest thread to the asyncio loop happens in exactly one
place: `LiveHub.publish_threadsafe` uses `loop.call_soon_threadsafe` to append
to a bounded queue. If the queue is full — a slow client, a burst of frames —
events are dropped rather than growing memory without bound. The dashboard
recovers by refetching `/api/twin/state`.

## Storage design

Telemetry is one wide table:

```sql
telemetry(id, device_id, metric, value REAL, ts INTEGER, quality INTEGER)
CREATE INDEX idx_telemetry_lookup ON telemetry (device_id, metric, ts DESC);
```

That single index covers every read the platform performs: latest-per-metric,
range scans for charts, and the window aggregates the rules engine needs.

`telemetry_rollup` keeps `(device_id, metric, minute_bucket)` counts, min, max
and sum, maintained by an upsert on every insert. Dashboard ranges longer than
three hours read the rollup instead of raw rows, which keeps a 24-hour chart at
1,440 points regardless of sample rate.

Schema changes are append-only entries in `_MIGRATIONS`; `PRAGMA user_version`
tracks what has been applied. Never edit a shipped migration — add a new one.

### Why SQLite

For a single site at a few hundred samples per second, SQLite in WAL mode is
faster than a networked database and has no operational cost. If you outgrow it,
`TelemetryRepository` is the only class that needs rewriting — see
[DEPLOYMENT.md](DEPLOYMENT.md#scaling-past-sqlite).

## Frontend

`web/` is plain ES modules; the only external dependency is three.js via an
import map. Structure:

| Module | Responsibility |
| ------ | -------------- |
| `api.js` | REST client, normalises errors into `ApiError` |
| `state.js` | The store plus a subscribe/emit bus and derived selectors |
| `live.js` | WebSocket with exponential backoff and heartbeat |
| `scene3d.js` | Three.js twin: floors, zones, assets, nodes, labels, picking |
| `charts.js` | Canvas line chart with hover readout |
| `panels.js` | All 2D DOM rendering |
| `main.js` | Bootstrap and event wiring |

Rendering is deliberately dumb: every panel is a "read the store, rewrite the
DOM" pass triggered by a store event. At this data volume that is cheaper than
any diffing scheme and much easier to debug.

`scene3d.js` is imported dynamically so that a CDN failure degrades to a
working 2D dashboard instead of a blank page.

## Coordinates

Twin model coordinates are metres. `x` runs west→east and `z` north→south across
the site footprint; `y` is height above the containing floor's `elevation`. The
scene is translated by `(-width/2, 0, -depth/2)` so the site centre is at the
world origin, which keeps `OrbitControls` predictable.
