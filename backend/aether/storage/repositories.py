"""Typed accessors over the SQLite schema.

Every repository takes a :class:`~aether.storage.database.Database` and owns
one table group.  Nothing here knows about HTTP or MQTT, which keeps the tests
fast and the layering honest.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from typing import Any, Dict, Iterable, List, Optional, Sequence

from ..models import Alert, Device, Reading, Rule, now_ms
from .database import Database

ROLLUP_BUCKET_MS = 60_000


def _loads(raw: Any, fallback):
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return fallback


def new_id(prefix: str) -> str:
    return "{0}_{1}".format(prefix, uuid.uuid4().hex[:12])


class DeviceRepository:
    def __init__(self, db: Database):
        self.db = db

    @staticmethod
    def _row_to_device(row: sqlite3.Row) -> Device:
        return Device(
            device_id=row["device_id"],
            name=row["name"],
            kind=row["kind"],
            firmware=row["firmware"],
            twin_node=row["twin_node"],
            created_at=row["created_at"],
            last_seen=row["last_seen"],
            meta=_loads(row["meta"], {}),
        )

    def get(self, device_id: str) -> Optional[Device]:
        row = self.db.execute(
            "SELECT * FROM devices WHERE device_id = ?", (device_id,)
        ).fetchone()
        return self._row_to_device(row) if row else None

    def list(self) -> List[Device]:
        rows = self.db.execute("SELECT * FROM devices ORDER BY device_id").fetchall()
        return [self._row_to_device(row) for row in rows]

    def upsert(self, device: Device) -> Device:
        self.db.execute(
            """
            INSERT INTO devices (device_id, name, kind, firmware, twin_node, created_at, last_seen, meta)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(device_id) DO UPDATE SET
                name      = excluded.name,
                kind      = excluded.kind,
                firmware  = excluded.firmware,
                twin_node = excluded.twin_node,
                meta      = excluded.meta
            """,
            (
                device.device_id,
                device.name,
                device.kind,
                device.firmware,
                device.twin_node,
                device.created_at,
                device.last_seen,
                json.dumps(device.meta),
            ),
        )
        self.db.commit()
        return self.get(device.device_id) or device

    def ensure(self, device_id: str, **defaults: Any) -> Device:
        """Return the stored device, auto-registering unknown ids."""

        existing = self.get(device_id)
        if existing is not None:
            return existing
        device = Device(
            device_id=device_id,
            name=defaults.get("name", device_id),
            kind=defaults.get("kind", "sensor"),
            firmware=defaults.get("firmware", ""),
            twin_node=defaults.get("twin_node", ""),
            meta=defaults.get("meta", {}),
        )
        return self.upsert(device)

    def touch(self, device_id: str, ts: Optional[int] = None) -> None:
        self.db.execute(
            "UPDATE devices SET last_seen = MAX(COALESCE(last_seen, 0), ?) WHERE device_id = ?",
            (ts or now_ms(), device_id),
        )
        self.db.commit()

    def update_meta(self, device_id: str, patch: Dict[str, Any]) -> Optional[Device]:
        device = self.get(device_id)
        if device is None:
            return None
        device.meta.update(patch)
        self.db.execute(
            "UPDATE devices SET meta = ? WHERE device_id = ?",
            (json.dumps(device.meta), device_id),
        )
        self.db.commit()
        return self.get(device_id)

    def delete(self, device_id: str) -> bool:
        cur = self.db.execute("DELETE FROM devices WHERE device_id = ?", (device_id,))
        self.db.execute("DELETE FROM telemetry WHERE device_id = ?", (device_id,))
        self.db.execute("DELETE FROM telemetry_rollup WHERE device_id = ?", (device_id,))
        self.db.commit()
        return cur.rowcount > 0


class TelemetryRepository:
    def __init__(self, db: Database):
        self.db = db

    def insert(self, readings: Sequence[Reading]) -> int:
        if not readings:
            return 0
        self.db.executemany(
            "INSERT INTO telemetry (device_id, metric, value, ts, quality) VALUES (?, ?, ?, ?, ?)",
            [(r.device_id, r.metric, float(r.value), int(r.ts), int(r.quality)) for r in readings],
        )
        self._update_rollup(readings)
        self.db.commit()
        return len(readings)

    def _update_rollup(self, readings: Iterable[Reading]) -> None:
        self.db.executemany(
            """
            INSERT INTO telemetry_rollup (device_id, metric, bucket, samples, min_value, max_value, sum_value)
            VALUES (?, ?, ?, 1, ?, ?, ?)
            ON CONFLICT(device_id, metric, bucket) DO UPDATE SET
                samples   = samples + 1,
                min_value = MIN(min_value, excluded.min_value),
                max_value = MAX(max_value, excluded.max_value),
                sum_value = sum_value + excluded.sum_value
            """,
            [
                (
                    r.device_id,
                    r.metric,
                    (int(r.ts) // ROLLUP_BUCKET_MS) * ROLLUP_BUCKET_MS,
                    float(r.value),
                    float(r.value),
                    float(r.value),
                )
                for r in readings
            ],
        )

    def metrics(self, device_id: str) -> List[str]:
        rows = self.db.execute(
            "SELECT DISTINCT metric FROM telemetry WHERE device_id = ? ORDER BY metric",
            (device_id,),
        ).fetchall()
        return [row["metric"] for row in rows]

    def latest(self, device_id: str) -> Dict[str, Reading]:
        """Most recent value of every metric the device has ever reported."""

        rows = self.db.execute(
            """
            SELECT t.device_id, t.metric, t.value, t.ts, t.quality
            FROM telemetry t
            JOIN (
                SELECT metric, MAX(ts) AS ts
                FROM telemetry
                WHERE device_id = ?
                GROUP BY metric
            ) newest ON newest.metric = t.metric AND newest.ts = t.ts
            WHERE t.device_id = ?
            """,
            (device_id, device_id),
        ).fetchall()
        return {
            row["metric"]: Reading(
                device_id=row["device_id"],
                metric=row["metric"],
                value=row["value"],
                ts=row["ts"],
                quality=row["quality"],
            )
            for row in rows
        }

    def series(
        self,
        device_id: str,
        metric: str,
        since: Optional[int] = None,
        until: Optional[int] = None,
        limit: int = 2000,
    ) -> List[Reading]:
        sql = "SELECT * FROM telemetry WHERE device_id = ? AND metric = ?"
        params: List[Any] = [device_id, metric]
        if since is not None:
            sql += " AND ts >= ?"
            params.append(int(since))
        if until is not None:
            sql += " AND ts <= ?"
            params.append(int(until))
        # `id` breaks ties so samples sharing a millisecond keep insertion order.
        sql += " ORDER BY ts DESC, id DESC LIMIT ?"
        params.append(int(limit))
        rows = self.db.execute(sql, params).fetchall()
        readings = [
            Reading(
                device_id=row["device_id"],
                metric=row["metric"],
                value=row["value"],
                ts=row["ts"],
                quality=row["quality"],
            )
            for row in rows
        ]
        readings.reverse()  # chronological for charting
        return readings

    def buckets(
        self, device_id: str, metric: str, since: int, until: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """Minute-resolution aggregates, used for long dashboard ranges."""

        sql = (
            "SELECT bucket, samples, min_value, max_value, sum_value "
            "FROM telemetry_rollup WHERE device_id = ? AND metric = ? AND bucket >= ?"
        )
        params: List[Any] = [device_id, metric, int(since)]
        if until is not None:
            sql += " AND bucket <= ?"
            params.append(int(until))
        sql += " ORDER BY bucket"
        return [
            {
                "ts": row["bucket"],
                "samples": row["samples"],
                "min": row["min_value"],
                "max": row["max_value"],
                "avg": row["sum_value"] / row["samples"] if row["samples"] else 0.0,
            }
            for row in self.db.execute(sql, params).fetchall()
        ]

    def window_aggregate(
        self, device_id: str, metric: str, since_ms: int, func: str
    ) -> Optional[float]:
        """``avg``/``min``/``max``/``count``/``delta`` over a trailing window."""

        func = func.lower()
        if func == "delta":
            rows = self.db.execute(
                """
                SELECT value FROM telemetry
                WHERE device_id = ? AND metric = ? AND ts >= ?
                ORDER BY ts
                """,
                (device_id, metric, int(since_ms)),
            ).fetchall()
            if len(rows) < 2:
                return None
            return float(rows[-1]["value"]) - float(rows[0]["value"])

        sql_func = {"avg": "AVG", "min": "MIN", "max": "MAX", "count": "COUNT"}.get(func)
        if sql_func is None:
            raise ValueError("unsupported aggregate: {0}".format(func))
        row = self.db.execute(
            "SELECT {0}(value) AS result FROM telemetry "
            "WHERE device_id = ? AND metric = ? AND ts >= ?".format(sql_func),
            (device_id, metric, int(since_ms)),
        ).fetchone()
        return None if row is None or row["result"] is None else float(row["result"])

    def prune(self, before_ts: int) -> int:
        cur = self.db.execute("DELETE FROM telemetry WHERE ts < ?", (int(before_ts),))
        self.db.execute("DELETE FROM telemetry_rollup WHERE bucket < ?", (int(before_ts),))
        self.db.commit()
        return cur.rowcount

    def count(self) -> int:
        return int(self.db.execute("SELECT COUNT(*) AS n FROM telemetry").fetchone()["n"])


class RuleRepository:
    def __init__(self, db: Database):
        self.db = db

    @staticmethod
    def _row_to_rule(row: sqlite3.Row) -> Rule:
        return Rule(
            rule_id=row["rule_id"],
            name=row["name"],
            expression=row["expression"],
            target=row["target"],
            severity=row["severity"],
            enabled=bool(row["enabled"]),
            for_seconds=row["for_seconds"],
            cooldown_seconds=row["cooldown_seconds"],
            message=row["message"],
            actions=_loads(row["actions"], []),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def list(self, enabled_only: bool = False) -> List[Rule]:
        sql = "SELECT * FROM rules"
        if enabled_only:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY name"
        return [self._row_to_rule(row) for row in self.db.execute(sql).fetchall()]

    def get(self, rule_id: str) -> Optional[Rule]:
        row = self.db.execute("SELECT * FROM rules WHERE rule_id = ?", (rule_id,)).fetchone()
        return self._row_to_rule(row) if row else None

    def save(self, rule: Rule) -> Rule:
        rule.updated_at = now_ms()
        self.db.execute(
            """
            INSERT INTO rules (rule_id, name, expression, target, severity, enabled,
                               for_seconds, cooldown_seconds, message, actions, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(rule_id) DO UPDATE SET
                name             = excluded.name,
                expression       = excluded.expression,
                target           = excluded.target,
                severity         = excluded.severity,
                enabled          = excluded.enabled,
                for_seconds      = excluded.for_seconds,
                cooldown_seconds = excluded.cooldown_seconds,
                message          = excluded.message,
                actions          = excluded.actions,
                updated_at       = excluded.updated_at
            """,
            (
                rule.rule_id,
                rule.name,
                rule.expression,
                rule.target,
                rule.severity,
                1 if rule.enabled else 0,
                rule.for_seconds,
                rule.cooldown_seconds,
                rule.message,
                json.dumps(rule.actions),
                rule.created_at,
                rule.updated_at,
            ),
        )
        self.db.commit()
        return self.get(rule.rule_id) or rule

    def delete(self, rule_id: str) -> bool:
        cur = self.db.execute("DELETE FROM rules WHERE rule_id = ?", (rule_id,))
        self.db.commit()
        return cur.rowcount > 0


class AlertRepository:
    def __init__(self, db: Database):
        self.db = db

    @staticmethod
    def _row_to_alert(row: sqlite3.Row) -> Alert:
        return Alert(
            alert_id=row["alert_id"],
            rule_id=row["rule_id"],
            device_id=row["device_id"],
            severity=row["severity"],
            message=row["message"],
            started_at=row["started_at"],
            resolved_at=row["resolved_at"],
            value=row["value"],
            context=_loads(row["context"], {}),
        )

    def open_for(self, rule_id: str, device_id: str) -> Optional[Alert]:
        row = self.db.execute(
            """
            SELECT * FROM alerts
            WHERE rule_id = ? AND device_id = ? AND resolved_at IS NULL
            ORDER BY started_at DESC LIMIT 1
            """,
            (rule_id, device_id),
        ).fetchone()
        return self._row_to_alert(row) if row else None

    def list(
        self,
        state: str = "all",
        device_id: Optional[str] = None,
        severity: Optional[str] = None,
        limit: int = 200,
    ) -> List[Alert]:
        sql = "SELECT * FROM alerts WHERE 1=1"
        params: List[Any] = []
        if state == "firing":
            sql += " AND resolved_at IS NULL"
        elif state == "resolved":
            sql += " AND resolved_at IS NOT NULL"
        if device_id:
            sql += " AND device_id = ?"
            params.append(device_id)
        if severity:
            sql += " AND severity = ?"
            params.append(severity)
        sql += " ORDER BY started_at DESC LIMIT ?"
        params.append(int(limit))
        return [self._row_to_alert(row) for row in self.db.execute(sql, params).fetchall()]

    def create(self, alert: Alert) -> Alert:
        self.db.execute(
            """
            INSERT INTO alerts (alert_id, rule_id, device_id, severity, message,
                                started_at, resolved_at, value, context)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                alert.alert_id,
                alert.rule_id,
                alert.device_id,
                alert.severity,
                alert.message,
                alert.started_at,
                alert.resolved_at,
                alert.value,
                json.dumps(alert.context),
            ),
        )
        self.db.commit()
        return alert

    def resolve(self, alert_id: str, ts: Optional[int] = None) -> Optional[Alert]:
        self.db.execute(
            "UPDATE alerts SET resolved_at = ? WHERE alert_id = ? AND resolved_at IS NULL",
            (ts or now_ms(), alert_id),
        )
        self.db.commit()
        row = self.db.execute("SELECT * FROM alerts WHERE alert_id = ?", (alert_id,)).fetchone()
        return self._row_to_alert(row) if row else None

    def counts_by_severity(self) -> Dict[str, int]:
        rows = self.db.execute(
            "SELECT severity, COUNT(*) AS n FROM alerts WHERE resolved_at IS NULL GROUP BY severity"
        ).fetchall()
        return {row["severity"]: row["n"] for row in rows}
