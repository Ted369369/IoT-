# HTTP API

Base URL: `http://127.0.0.1:8000`. Interactive docs are generated at `/docs`,
the raw schema at `/openapi.json`.

Timestamps are integer milliseconds since the Unix epoch. Errors use
`{"detail": "..."}` with a conventional status code.

## System

### `GET /api/health`

```json
{
  "status": "ok",
  "version": "0.1.0",
  "uptime_ms": 431000,
  "mqtt": {"available": true, "enabled": true, "connected": true, "host": "localhost",
           "port": 1883, "queued": 0, "last_error": ""},
  "devices": {"total": 8, "online": 8},
  "alerts": {"warning": 2, "critical": 1},
  "telemetry_rows": 148230,
  "twin": {"loaded": true, "nodes": 10, "issues": ""},
  "live_clients": 1,
  "stats": {"frames": 3120, "readings": 14980, "decode_errors": 0,
            "alerts_fired": 5, "alerts_resolved": 4, "last_frame_at": 1712345678000}
}
```

`doctor` and the dashboard's stat strip both read this. `mqtt.last_error` is the
first place to look when devices are silent.

## Devices

| Method | Path | Purpose |
| ------ | ---- | ------- |
| `GET` | `/api/devices` | Roster with online counts |
| `POST` | `/api/devices` | Register explicitly (201, or 409 if it exists) |
| `GET` | `/api/devices/{id}` | Record plus latest values, metric list, open alerts |
| `PATCH` | `/api/devices/{id}` | Rename, re-`kind`, bind `twin_node`, merge `meta` |
| `DELETE` | `/api/devices/{id}` | Remove the device and all its telemetry (204) |
| `POST` | `/api/devices/{id}/command` | Publish to the device's `cmd` topic |
| `POST` | `/api/devices/directory/publish` | Publish the retained `sys/directory` roster |

Devices auto-register on their first frame, so `POST /api/devices` is only
needed when you want to pre-bind a device to a twin node before it ships.

`PATCH` rejects a `twin_node` that is not in the loaded twin model (400), which
catches typos before they silently hide a device from the 3D view.

`POST .../command` always returns 200; `delivered: false` with a `detail`
explains a broker that is down rather than failing the request.

## Telemetry

### `POST /api/telemetry` → 202

```json
{"device_id": "ESP-CLIMATE-01", "ts": 1712345678000,
 "metrics": {"temp": 22.4, "humidity": 51}, "quality": 100, "meta": {"fw": "1.0.0"}}
```

`ts` defaults to now, `quality` is clamped to 0–100, and an empty `metrics`
object is a 400. The response reports what was stored and any rule transitions
the frame caused:

```json
{"stored": 2, "outcomes": [{"rule_id": "rul_…", "device_id": "…", "event": "fired", "alert": {…}}]}
```

### `POST /api/telemetry/batch` → 202

An array of the same objects. Returns `{"accepted": n, "stored": m}`.

### `GET /api/telemetry/{id}/series`

| Query | Default | Notes |
| ----- | ------- | ----- |
| `metric` | required | |
| `minutes` | 60 | 1 … 129 600 |
| `limit` | 2000 | raw mode only |
| `rollup` | false | minute buckets: `{ts, samples, min, max, avg}` |

Raw points come back chronologically as `{ts, value, quality}`. Ties on `ts` keep
insertion order. Ranges beyond a few hours should use `rollup=true`; the
dashboard switches automatically above three hours.

### Others

* `GET /api/telemetry/{id}/latest` — newest value per metric
* `GET /api/telemetry/{id}/metrics` — metric names this device has reported
* `DELETE /api/telemetry/prune?older_than_days=30` — manual retention sweep

## Rules

| Method | Path | Purpose |
| ------ | ---- | ------- |
| `GET` | `/api/rules` | All rules |
| `POST` | `/api/rules` | Create (201) |
| `GET` | `/api/rules/{id}` | One rule plus its open alerts |
| `PATCH` | `/api/rules/{id}` | Partial update |
| `DELETE` | `/api/rules/{id}` | Remove (204) |
| `GET` | `/api/rules/functions` | Expression-language catalogue |
| `POST` | `/api/rules/preview` | Dry-run an expression against a device |
| `POST` | `/api/rules/evaluate` | Force a pass over every device |

Create/patch bodies:

```json
{"name": "High CO2", "expression": "avg(co2, 300) > 1200", "target": "ESP-CLIMATE-*",
 "severity": "warning", "enabled": true, "for_seconds": 30, "cooldown_seconds": 300,
 "message": "CO2 at {device} is {values}",
 "actions": [{"type": "mqtt", "topic": "aether/dev/{device_id}/cmd", "payload": {"fan": true}}]}
```

Expressions are validated at write time — a bad expression is a 400 with the
parser's message, never a silently broken rule. `severity` must be `info`,
`warning` or `critical`.

`POST /api/rules/preview` returns the metric snapshot it evaluated against,
which is what the dashboard's Preview button shows:

```json
{"device_id": "ESP-CLIMATE-01", "expression": "avg(co2, 300) > 1200",
 "metrics_used": ["co2"], "snapshot": {"co2": 1340.0}, "result": true, "matches": true}
```

## Alerts

* `GET /api/alerts?state=firing|resolved|all&device_id=&severity=&limit=` —
  newest first, with an open-alert count per severity.
* `POST /api/alerts/{id}/resolve` — manual acknowledgement.
* `GET /api/alerts/actions/history` — recent action dispatches with an `ok`
  flag, so you can tell whether a webhook actually landed.

## WebSocket `/ws`

On connect the server sends one snapshot, then streams events:

```json
{"event": "snapshot",  "data": {"devices": [...], "alerts": [...]}}
{"event": "telemetry", "data": {"device_id": "…", "ts": …, "metrics": {…}, "device_name": "…"}}
{"event": "alert",     "data": {"rule_id": "…", "event": "fired", "alert": {…}}}
{"event": "device_status", "data": {"device_id": "…", "status": {…}}}
{"event": "decode_error",  "data": {"topic": "…", "error": "…"}}
```

Clients should send any text frame periodically as a keepalive — the dashboard
sends `ping` every 20 s. The server's outbound queue is bounded at 500 events;
under a burst it drops rather than growing memory, and clients recover by
refetching `/api/twin/state`.

## Twin

* `GET /api/twin` — the scene model plus validation issues.
* `GET /api/twin/state` — **the cold-start endpoint**: twin, device→node
  placements, devices, latest values, open alerts, rules and health in one
  round trip.
* `POST /api/twin/reload` — re-read `twin_model.json` from disk without a
  restart; 400 with the parse error if the file is broken.

## Status codes

| Code | Meaning |
| ---- | ------- |
| 400 | Malformed body, invalid expression, unknown twin node |
| 404 | Unknown device / rule / alert |
| 409 | Device already exists |
| 422 | Pydantic validation failure (wrong types) |
| 503 | Twin model failed to load |
