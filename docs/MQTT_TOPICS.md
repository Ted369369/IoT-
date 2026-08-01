# MQTT topics

The root is configurable (`AETHER_MQTT_TOPIC_ROOT`, default `aether`). Every
topic below is written relative to that root.

## Uplink — device to platform

### `aether/dev/<device_id>/telemetry`

Not retained. QoS 1. The decoder accepts three shapes:

```jsonc
// canonical
{"ts": 1712345678000, "metrics": {"temp": 22.4, "humidity": 51}, "fw": "1.0.0"}

// flat — timestamped on arrival
{"temp": 22.4, "humidity": 51, "rssi": -67}

// bare value or key=value, for tiny sketches
22.4
temp=22.4,rh=51
```

Rules:

* `ts` may be seconds, milliseconds or microseconds — it is normalised to ms.
  Missing or non-positive timestamps fall back to arrival time.
* Numeric fields (including booleans, which become `1.0`/`0.0`) are metrics.
* Non-numeric fields become frame metadata. `fw`, `firmware`, `ip`, `ssid`,
  `model`, `site` and `zone` are copied onto the device record.
* `q` or `quality` sets sample quality, clamped to 0–100.
* `NaN` and `Infinity` are discarded rather than stored.

### `aether/dev/<device_id>/status`

**Retained**, and registered as the MQTT Last Will so an unplugged node flips to
offline without server-side timeouts.

```json
{"online": true, "fw": "1.0.0", "kind": "climate", "ip": "10.0.0.42", "ssid": "plant-iot", "boot": 3}
```

Bare `online` / `offline` / `1` / `0` payloads are also understood.

## Downlink — platform to device

### `aether/dev/<device_id>/cmd`

Published by `POST /api/devices/{id}/command` and by rule actions of type
`mqtt`. The reference firmware understands:

| Payload | Effect |
| ------- | ------ |
| `{"identify": true}` | Blink the onboard LED six times |
| `{"interval_ms": 5000}` | Change the publish period at runtime |
| `{"reboot": true}` | Publish an offline status, then restart |

Anything else is ignored, so extending the command vocabulary is a firmware-only
change.

## System topics

### `aether/sys/alerts`

Not retained. Published on every alert transition:

```json
{"event": "fired", "alert": {"alert_id": "alr_...", "rule_id": "rul_...", "device_id": "PLC-PRESS-01",
                             "severity": "critical", "message": "…", "state": "firing",
                             "started_at": 1712345678000, "value": 1.82,
                             "context": {"metrics": {"vibration": 1.82}, "expression": "avg(vibration, 60) > 1.2"}}}
```

`event` is `fired` or `resolved`.

### `aether/sys/directory`

**Retained**, published on demand via `POST /api/devices/directory/publish`. An
array of device records, so a late-joining client can bootstrap the roster
without touching the HTTP API.

## Subscriptions

The platform subscribes to a single wildcard: `aether/dev/+/#`. Channels other
than `telemetry`, `data`, `up` and `status` are ignored, which leaves the tree
open for device-specific extensions without touching ingest.

## Broker notes

* **Mosquitto** — the default `localhost:1883` config works out of the box. For
  anything beyond a lab, set `allow_anonymous false` and add a password file.
* **HiveMQ Cloud / EMQX Cloud** — set `AETHER_MQTT_TLS=1`, port `8883`, and
  supply username/password. The ESP sketch needs `AETHER_MQTT_TLS 1`; replace
  `setInsecure()` with a pinned trust anchor before shipping hardware.
* **QoS** — ingest subscribes and publishes at QoS 1 by default
  (`AETHER_MQTT_QOS`). Telemetry is idempotent per `(device, metric, ts)` in
  practice, so duplicate delivery is harmless.
* **Outbox** — if the broker is down when the platform wants to publish, up to
  1,000 messages are buffered and flushed on reconnect; beyond that the oldest
  are dropped with a warning.
