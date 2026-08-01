"""Schema migrations and repository behaviour."""

from __future__ import annotations

from aether.models import Alert, Device, Reading, now_ms
from aether.storage.database import SCHEMA_VERSION, Database, migrate
from aether.storage.repositories import new_id


class TestMigrations:
    def test_fresh_database_is_at_head(self, tmp_path):
        db = Database(tmp_path / "a.db")
        assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION

    def test_migrations_are_idempotent(self, tmp_path):
        db = Database(tmp_path / "b.db")
        assert migrate(db.connection()) == SCHEMA_VERSION
        assert migrate(db.connection()) == SCHEMA_VERSION

    def test_wal_is_enabled(self, tmp_path):
        db = Database(tmp_path / "c.db")
        assert db.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"


class TestDeviceRepository:
    def test_ensure_auto_registers(self, platform):
        device = platform.devices.ensure("NEW-1")
        assert device.device_id == "NEW-1"
        assert platform.devices.get("NEW-1") is not None

    def test_upsert_updates_without_duplicating(self, platform):
        platform.devices.upsert(Device(device_id="D1", name="first"))
        platform.devices.upsert(Device(device_id="D1", name="second"))
        assert len(platform.devices.list()) == 1
        assert platform.devices.get("D1").name == "second"

    def test_touch_never_moves_last_seen_backwards(self, platform):
        platform.devices.ensure("D1")
        platform.devices.touch("D1", 5000)
        platform.devices.touch("D1", 1000)
        assert platform.devices.get("D1").last_seen == 5000

    def test_online_depends_on_last_seen(self, platform):
        platform.devices.ensure("D1")
        platform.devices.touch("D1", now_ms())
        assert platform.devices.get("D1").is_online(90) is True
        platform.devices.touch("D1", now_ms() + 1)
        stale = platform.devices.get("D1")
        stale.last_seen = now_ms() - 200_000
        assert stale.is_online(90) is False

    def test_delete_cascades_to_telemetry(self, platform):
        platform.devices.ensure("D1")
        platform.telemetry.insert([Reading("D1", "temp", 20.0)])
        assert platform.devices.delete("D1") is True
        assert platform.telemetry.metrics("D1") == []


class TestTelemetryRepository:
    def test_latest_returns_the_newest_per_metric(self, platform):
        platform.devices.ensure("D1")
        platform.telemetry.insert(
            [
                Reading("D1", "temp", 20.0, ts=1000),
                Reading("D1", "temp", 22.0, ts=2000),
                Reading("D1", "rh", 50.0, ts=1500),
            ]
        )
        latest = platform.telemetry.latest("D1")
        assert latest["temp"].value == 22.0
        assert latest["rh"].value == 50.0

    def test_series_is_chronological(self, platform):
        platform.devices.ensure("D1")
        platform.telemetry.insert(
            [Reading("D1", "temp", float(i), ts=1000 + i * 100) for i in range(10)]
        )
        series = platform.telemetry.series("D1", "temp", limit=5)
        assert [r.value for r in series] == [5.0, 6.0, 7.0, 8.0, 9.0]

    def test_window_aggregates(self, platform):
        platform.devices.ensure("D1")
        base = now_ms()
        platform.telemetry.insert(
            [Reading("D1", "temp", value, ts=base + i * 1000) for i, value in enumerate([10, 20, 30])]
        )
        since = base - 1000
        assert platform.telemetry.window_aggregate("D1", "temp", since, "avg") == 20.0
        assert platform.telemetry.window_aggregate("D1", "temp", since, "min") == 10.0
        assert platform.telemetry.window_aggregate("D1", "temp", since, "max") == 30.0
        assert platform.telemetry.window_aggregate("D1", "temp", since, "count") == 3.0
        assert platform.telemetry.window_aggregate("D1", "temp", since, "delta") == 20.0

    def test_delta_needs_two_samples(self, platform):
        platform.devices.ensure("D1")
        platform.telemetry.insert([Reading("D1", "temp", 10.0, ts=now_ms())])
        assert platform.telemetry.window_aggregate("D1", "temp", 0, "delta") is None

    def test_rollup_buckets_accumulate(self, platform):
        platform.devices.ensure("D1")
        bucket = (now_ms() // 60_000) * 60_000
        platform.telemetry.insert(
            [
                Reading("D1", "temp", 10.0, ts=bucket + 1000),
                Reading("D1", "temp", 30.0, ts=bucket + 2000),
            ]
        )
        buckets = platform.telemetry.buckets("D1", "temp", since=bucket)
        assert len(buckets) == 1
        assert buckets[0]["samples"] == 2
        assert buckets[0]["avg"] == 20.0
        assert buckets[0]["min"] == 10.0
        assert buckets[0]["max"] == 30.0

    def test_prune_removes_old_rows(self, platform):
        platform.devices.ensure("D1")
        platform.telemetry.insert(
            [Reading("D1", "temp", 1.0, ts=1000), Reading("D1", "temp", 2.0, ts=now_ms())]
        )
        assert platform.telemetry.prune(50_000) == 1
        assert platform.telemetry.count() == 1


class TestRuleAndAlertRepositories:
    def test_rule_round_trip(self, platform, make_rule):
        rule = make_rule("temp > 30", name="hot", actions=[{"type": "log"}])
        platform.rules.save(rule)
        stored = platform.rules.get(rule.rule_id)
        assert stored.name == "hot"
        assert stored.actions == [{"type": "log"}]

    def test_enabled_only_filter(self, platform, make_rule):
        platform.rules.save(make_rule("temp > 1", name="on", enabled=True))
        platform.rules.save(make_rule("temp > 2", name="off", enabled=False))
        assert [r.name for r in platform.rules.list(enabled_only=True)] == ["on"]

    def test_open_alert_lookup_and_resolution(self, platform):
        alert = Alert(
            alert_id=new_id("alr"), rule_id="R1", device_id="D1", severity="warning", message="hot"
        )
        platform.alerts.create(alert)
        assert platform.alerts.open_for("R1", "D1") is not None
        resolved = platform.alerts.resolve(alert.alert_id)
        assert resolved.state == "resolved"
        assert platform.alerts.open_for("R1", "D1") is None

    def test_counts_by_severity_only_counts_open_alerts(self, platform):
        for severity in ("warning", "critical", "critical"):
            platform.alerts.create(
                Alert(
                    alert_id=new_id("alr"),
                    rule_id="R",
                    device_id="D",
                    severity=severity,
                    message="x",
                )
            )
        assert platform.alerts.counts_by_severity() == {"warning": 1, "critical": 2}
