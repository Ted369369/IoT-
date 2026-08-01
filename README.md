# Aether — IoT Digital Twin Platform

An end-to-end industrial IoT stack: ESP8266 firmware publishes over MQTT, a
Python service decodes and stores the telemetry, a debounced rules engine turns
thresholds into alerts, and a browser dashboard renders the whole site as a live
3D digital twin.

No build step, no external database, no cloud account required. Clone it, run
two commands, and watch a simulated factory light up.

```
firmware ──MQTT──▶ ingest ──▶ SQLite time-series ──▶ REST + WebSocket ──▶ 3D dashboard
                     │                                      ▲
                     └──────▶ rules engine ──▶ alerts ──────┘
                                    │
                                    └──▶ actions: mqtt · webhook · log
```

## Quickstart

```bash
python -m venv .venv && .venv/Scripts/activate   # Windows; use bin/activate elsewhere
pip install -r requirements.txt
python -m aether.cli seed --history-minutes 120
python -m aether.cli serve
```

Open <http://127.0.0.1:8000/>. To fill it with live data, run this in a second
terminal — it needs no MQTT broker, and posts to the running server so the
dashboard updates in real time:

```bash
python -m aether.cli simulate --http --interval 2
```

Within the first three minutes the seeded rules start firing: the mains meter
trips its overload threshold, press 1 develops a bearing vibration, the cold
room drifts above 8 °C, and CO₂ builds up in the production hall. Alerts appear
in the ticker, the affected nodes pulse red in the 3D view, and each one
resolves on its own once the simulated excursion passes.

With a real broker (Mosquitto, HiveMQ, EMQX), point `.env` at it and drop
`--direct` to exercise the full MQTT path:

```bash
cp .env.example .env      # edit AETHER_MQTT_HOST etc.
python -m aether.cli simulate --interval 2
```

## What's in the box

| Layer | Location | Notes |
| ----- | -------- | ----- |
| Firmware | [`firmware/esp8266_node/`](firmware/esp8266_node/) | One sketch, JSON uplink, retained status with MQTT Last Will, downlink commands |
| Ingest | [`backend/aether/ingest/`](backend/aether/ingest/) | Reconnecting MQTT bridge, tolerant payload decoder, throttled rule evaluation |
| Storage | [`backend/aether/storage/`](backend/aether/storage/) | SQLite in WAL mode, versioned migrations, minute rollups, retention sweep |
| Rules | [`backend/aether/rules/`](backend/aether/rules/) | AST-sandboxed expression language, debounce + cooldown, action dispatch |
| Twin | [`backend/aether/twin/`](backend/aether/twin/) | Scene model shared by backend and browser, validated on load |
| API | [`backend/aether/api/`](backend/aether/api/) | FastAPI REST + `/ws` live feed, OpenAPI docs at `/docs` |
| Dashboard | [`web/`](web/) | Three.js twin, canvas charts, rule editor — plain ES modules |
| Tests | [`tests/`](tests/) | ~110 assertions across decoding, storage, rules, twin and HTTP |

## The rules language

Rules are readable expressions evaluated against a device's most recent values.
They are parsed with `ast` and walked by an interpreter with a fixed node
whitelist — `eval` is never called, and attribute access, imports and
comprehensions are rejected at save time.

```python
temp > 30 and humidity > 70          # instantaneous thresholds
avg(co2, 300) > 1200                 # 5-minute mean
delta(pressure, 900) < -3            # trend over 15 minutes
not online                           # liveness
abs(vibration - 0.5) > 0.25 and age(vibration) < 60
```

Window functions: `avg` `min` `max` `count` `delta` — each takes
`(metric, seconds)`. Metric helpers: `age(metric)`, `defined(metric)`. Scalars:
`abs` `round` `floor` `ceil` `sqrt` `clamp`.

A missing metric never satisfies an ordering comparison, so a rule like
`temp < 5` cannot fire on a device that has never reported `temp`.

Each rule carries `for_seconds` (the condition must hold continuously before
firing) and `cooldown_seconds` (minimum gap between consecutive firings), which
is what keeps a flapping sensor from producing a hundred alerts a minute.

See [`docs/RULES.md`](docs/RULES.md) for the full reference.

## Documentation

* [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — layering, data flow, threading model
* [`docs/API.md`](docs/API.md) — every REST endpoint and the WebSocket protocol
* [`docs/MQTT_TOPICS.md`](docs/MQTT_TOPICS.md) — topic tree and payload shapes
* [`docs/RULES.md`](docs/RULES.md) — expression language and alert lifecycle
* [`docs/TWIN_MODEL.md`](docs/TWIN_MODEL.md) — how to model your own site
* [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) — Docker, systemd, reverse proxy, scaling

## CLI

```bash
python -m aether.cli serve [--host H --port P --reload]
python -m aether.cli simulate [--http | --direct] [--api-url URL] [--interval S] [--duration S]
python -m aether.cli seed [--history-minutes N]
python -m aether.cli ingest              # MQTT ingest without the HTTP API
python -m aether.cli doctor [--check-broker]
python -m aether.cli rules export|import PATH
```

`doctor` is the first thing to run when something looks wrong — it checks
dependencies, the twin model, the database and (optionally) broker reachability.

## Configuration

Every setting has a working default; override via environment variables or a
`.env` file in the repository root (loaded without `python-dotenv`). See
[`.env.example`](.env.example) for the complete list.

## Tests

```bash
pip install -r requirements-dev.txt
pytest
ruff check .
```

Tests run against a temporary SQLite file and a fixture twin model; none of them
need a broker or network access.

## License

MIT — see [LICENSE](LICENSE).
