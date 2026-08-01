"""SQLite connection handling and schema migrations.

SQLite is used as a compact time-series store: WAL journalling keeps the
ingest writer from blocking API readers, and telemetry lives in one wide table
indexed by ``(device_id, metric, ts)`` which covers every query the API makes.

Connections are per-thread.  The ingest loop, the rules engine and the HTTP
workers each get their own handle from the same :class:`Database`.
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Iterable, List, Optional, Tuple

SCHEMA_VERSION = 3

_MIGRATIONS: List[Tuple[int, str]] = [
    (
        1,
        """
        CREATE TABLE IF NOT EXISTS devices (
            device_id   TEXT PRIMARY KEY,
            name        TEXT NOT NULL DEFAULT '',
            kind        TEXT NOT NULL DEFAULT 'sensor',
            firmware    TEXT NOT NULL DEFAULT '',
            twin_node   TEXT NOT NULL DEFAULT '',
            created_at  INTEGER NOT NULL,
            last_seen   INTEGER,
            meta        TEXT NOT NULL DEFAULT '{}'
        );

        CREATE TABLE IF NOT EXISTS telemetry (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            device_id   TEXT NOT NULL,
            metric      TEXT NOT NULL,
            value       REAL NOT NULL,
            ts          INTEGER NOT NULL,
            quality     INTEGER NOT NULL DEFAULT 100
        );

        CREATE INDEX IF NOT EXISTS idx_telemetry_lookup
            ON telemetry (device_id, metric, ts DESC);
        CREATE INDEX IF NOT EXISTS idx_telemetry_ts
            ON telemetry (ts);
        """,
    ),
    (
        2,
        """
        CREATE TABLE IF NOT EXISTS rules (
            rule_id          TEXT PRIMARY KEY,
            name             TEXT NOT NULL,
            expression       TEXT NOT NULL,
            target           TEXT NOT NULL DEFAULT '*',
            severity         TEXT NOT NULL DEFAULT 'warning',
            enabled          INTEGER NOT NULL DEFAULT 1,
            for_seconds      INTEGER NOT NULL DEFAULT 0,
            cooldown_seconds INTEGER NOT NULL DEFAULT 300,
            message          TEXT NOT NULL DEFAULT '',
            actions          TEXT NOT NULL DEFAULT '[]',
            created_at       INTEGER NOT NULL,
            updated_at       INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS alerts (
            alert_id    TEXT PRIMARY KEY,
            rule_id     TEXT NOT NULL,
            device_id   TEXT NOT NULL,
            severity    TEXT NOT NULL,
            message     TEXT NOT NULL DEFAULT '',
            started_at  INTEGER NOT NULL,
            resolved_at INTEGER,
            value       REAL,
            context     TEXT NOT NULL DEFAULT '{}'
        );

        CREATE INDEX IF NOT EXISTS idx_alerts_open
            ON alerts (resolved_at, started_at DESC);
        CREATE INDEX IF NOT EXISTS idx_alerts_rule_device
            ON alerts (rule_id, device_id, resolved_at);
        """,
    ),
    (
        3,
        """
        -- Rolled-up minute buckets keep dashboard range queries cheap once the
        -- raw table grows past a few million rows.
        CREATE TABLE IF NOT EXISTS telemetry_rollup (
            device_id   TEXT NOT NULL,
            metric      TEXT NOT NULL,
            bucket      INTEGER NOT NULL,
            samples     INTEGER NOT NULL,
            min_value   REAL NOT NULL,
            max_value   REAL NOT NULL,
            sum_value   REAL NOT NULL,
            PRIMARY KEY (device_id, metric, bucket)
        );
        """,
    ),
]


def connect(path: Path) -> sqlite3.Connection:
    """Open a tuned SQLite connection, creating parent directories as needed."""

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=15.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=15000")
    return conn


def migrate(conn: sqlite3.Connection) -> int:
    """Apply every migration newer than the connection's ``user_version``."""

    current = conn.execute("PRAGMA user_version").fetchone()[0]
    for version, script in _MIGRATIONS:
        if version <= current:
            continue
        conn.executescript(script)
        conn.execute("PRAGMA user_version = {0}".format(version))
        current = version
    conn.commit()
    return current


class Database:
    """Thread-local connection pool over a single SQLite file."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._local = threading.local()
        self._lock = threading.Lock()
        self._migrated = False
        self.connection()  # fail fast if the path is unusable

    def connection(self) -> sqlite3.Connection:
        conn: Optional[sqlite3.Connection] = getattr(self._local, "conn", None)
        if conn is None:
            conn = connect(self.path)
            self._local.conn = conn
            with self._lock:
                if not self._migrated:
                    migrate(conn)
                    self._migrated = True
        return conn

    def execute(self, sql: str, params: Iterable = ()) -> sqlite3.Cursor:
        return self.connection().execute(sql, tuple(params))

    def executemany(self, sql: str, seq_of_params: Iterable[Iterable]) -> sqlite3.Cursor:
        return self.connection().executemany(sql, [tuple(p) for p in seq_of_params])

    def commit(self) -> None:
        self.connection().commit()

    def close(self) -> None:
        conn: Optional[sqlite3.Connection] = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None

    def vacuum(self) -> None:
        self.connection().execute("VACUUM")
