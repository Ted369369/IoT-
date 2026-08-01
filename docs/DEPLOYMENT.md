# Deployment

## Docker Compose (broker + platform)

```bash
cp .env.example .env          # set AETHER_MQTT_HOST=mosquitto
docker compose up -d --build
docker compose exec aether python -m aether.cli seed
```

* Dashboard: <http://localhost:8000/>
* Broker: `localhost:1883`
* Telemetry and the database live in the named volume `aether-data`, so
  `docker compose down` does not lose history (`down -v` does).

The compose file also carries an optional `simulator` profile:

```bash
docker compose --profile demo up -d
```

## Bare metal

```bash
python -m venv /opt/aether/.venv
/opt/aether/.venv/bin/pip install -r requirements.txt
```

`/etc/systemd/system/aether.service`:

```ini
[Unit]
Description=Aether IoT digital-twin platform
After=network-online.target mosquitto.service
Wants=network-online.target

[Service]
Type=simple
User=aether
WorkingDirectory=/opt/aether
EnvironmentFile=/opt/aether/.env
ExecStart=/opt/aether/.venv/bin/python -m aether.cli serve --host 0.0.0.0
Restart=always
RestartSec=5
# The service only ever writes to its data directory.
ProtectSystem=strict
ReadWritePaths=/opt/aether/data
PrivateTmp=true
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl enable --now aether
journalctl -u aether -f
```

### Splitting ingest from the API

`python -m aether.cli ingest` runs the MQTT pipeline without the HTTP server.
Point both processes at the same `AETHER_DB_PATH` and give them **different**
`AETHER_MQTT_CLIENT_ID`s — brokers disconnect duplicate client ids. Run the API
process with `AETHER_MQTT_PORT=0` so only the ingest process holds the
subscription.

## Reverse proxy

WebSocket upgrade must be forwarded or the dashboard falls back to polling
`/api/health` and never goes live.

```nginx
server {
    listen 443 ssl http2;
    server_name aether.example.com;

    location / {
        proxy_pass         http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header   Upgrade $http_upgrade;
        proxy_set_header   Connection "upgrade";
        proxy_set_header   Host $host;
        proxy_set_header   X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header   X-Forwarded-Proto $scheme;
        proxy_read_timeout 3600s;   # live sockets are long-lived
    }
}
```

Set `AETHER_API_CORS_ORIGINS` to your real origin — the `*` default is a
development convenience, not a production setting.

## Security

The platform ships **without authentication**. Do not expose it directly to the
internet. Options, roughly in order of effort:

1. Keep it on the plant LAN or behind a VPN.
2. Put HTTP basic auth on the reverse proxy.
3. Front it with an OAuth proxy (oauth2-proxy, Authelia).

Also worth doing:

* Turn off anonymous access on the broker and give each device its own
  credentials; `aether/dev/<id>/#` ACLs stop one compromised node from
  impersonating another.
* Use TLS to the broker (`AETHER_MQTT_TLS=1`, port 8883) once devices leave the
  local network.
* Rule expressions are sandboxed, but **webhook actions are not** — anyone who
  can create a rule can make the server issue outbound POSTs. Treat rule-editing
  access as trusted.

## Backup

```bash
sqlite3 data/aether.db ".backup '/backups/aether-$(date +%F).db'"
```

`.backup` is safe against a live WAL database; copying the file directly is not.
Rules and devices are small — `aether.cli rules export` gives you a
human-readable copy worth keeping in version control.

## Retention

`AETHER_RETENTION_DAYS` (default 30) drives a background sweep every
`AETHER_RETENTION_SWEEP_SECONDS`. Set it to `0` to keep everything forever.
SQLite does not return freed pages to the filesystem automatically; run
`VACUUM` occasionally if the file matters:

```bash
sqlite3 data/aether.db "VACUUM;"
```

## Capacity

Rough numbers on a small VPS (2 vCPU, 4 GB):

| Metric | Value |
| ------ | ----- |
| Sustained ingest | ~2,000 readings/s |
| Storage | ~40 bytes/reading after index overhead |
| 50 devices × 6 metrics × 0.2 Hz | ~5 M rows/month, ~250 MB |
| Rule evaluation | <1 ms per device per pass for simple expressions |

Window functions hit the database, so a rule using `avg(metric, 3600)` on a
high-rate device is the usual first bottleneck. Prefer shorter windows, or lower
`AETHER_RULE_MIN_INTERVAL` sensitivity by raising it.

### Scaling past SQLite

`TelemetryRepository` is the only class that touches the telemetry tables. To
move to TimescaleDB or ClickHouse, reimplement its seven methods (`insert`,
`latest`, `series`, `buckets`, `window_aggregate`, `metrics`, `prune`) and hand
the new instance to `Platform`. Nothing else in the codebase needs to change.

## Health checks

```bash
curl -fsS http://127.0.0.1:8000/api/health | jq '.status, .mqtt.connected, .devices'
```

For container orchestration, treat a non-200 as unhealthy. `mqtt.connected:
false` while `mqtt.enabled: true` means the broker is unreachable — the API is
still serving, so it should not fail the liveness probe, only alert.
