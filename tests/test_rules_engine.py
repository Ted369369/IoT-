"""The alert state machine: firing, debounce, cooldown, resolution, actions."""

from __future__ import annotations

import threading
import time

from aether.models import Frame, now_ms
from aether.rules.actions import ActionDispatcher


def push(platform, device_id: str, metrics: dict, ts: int = None) -> None:
    platform.devices.ensure(device_id)
    platform.telemetry.insert(
        Frame(device_id=device_id, ts=ts or now_ms(), metrics=metrics).readings()
    )
    platform.devices.touch(device_id, ts or now_ms())


class TestFiring:
    def test_condition_true_creates_an_alert(self, platform, make_rule):
        platform.rules.save(make_rule("temp > 30", name="hot"))
        push(platform, "D1", {"temp": 35})

        outcomes = platform.engine.evaluate_device("D1")
        assert [o.event for o in outcomes] == ["fired"]
        assert len(platform.alerts.list(state="firing")) == 1

    def test_condition_false_creates_nothing(self, platform, make_rule):
        platform.rules.save(make_rule("temp > 30"))
        push(platform, "D1", {"temp": 20})
        assert platform.engine.evaluate_device("D1") == []

    def test_an_open_alert_is_not_duplicated(self, platform, make_rule):
        platform.rules.save(make_rule("temp > 30"))
        push(platform, "D1", {"temp": 35})
        platform.engine.evaluate_device("D1")
        platform.engine.evaluate_device("D1")
        assert len(platform.alerts.list(state="firing")) == 1

    def test_disabled_rules_never_fire(self, platform, make_rule):
        platform.rules.save(make_rule("temp > 30", enabled=False))
        push(platform, "D1", {"temp": 99})
        assert platform.engine.evaluate_device("D1") == []

    def test_alert_context_captures_the_triggering_values(self, platform, make_rule):
        platform.rules.save(make_rule("temp > 30", name="hot"))
        push(platform, "D1", {"temp": 35, "rh": 60})
        platform.engine.evaluate_device("D1")
        alert = platform.alerts.list(state="firing")[0]
        assert alert.context["metrics"] == {"temp": 35.0}
        assert alert.value == 35.0


class TestTargeting:
    def test_glob_targets(self, platform, make_rule):
        platform.rules.save(make_rule("temp > 30", target="ESP-*"))
        push(platform, "ESP-01", {"temp": 40})
        push(platform, "PLC-01", {"temp": 40})
        assert [o.event for o in platform.engine.evaluate_device("ESP-01")] == ["fired"]
        assert platform.engine.evaluate_device("PLC-01") == []

    def test_comma_separated_targets(self, platform, make_rule):
        platform.rules.save(make_rule("temp > 30", target="A-*, B-*"))
        push(platform, "B-9", {"temp": 40})
        assert [o.event for o in platform.engine.evaluate_device("B-9")] == ["fired"]


class TestDebounceAndCooldown:
    def test_for_seconds_delays_the_alert(self, platform, make_rule):
        platform.rules.save(make_rule("temp > 30", for_seconds=60))
        base = now_ms()
        push(platform, "D1", {"temp": 35}, ts=base)

        first = platform.engine.evaluate_device("D1", reference_ms=base)
        assert [o.event for o in first] == ["pending"]

        later = platform.engine.evaluate_device("D1", reference_ms=base + 61_000)
        assert [o.event for o in later] == ["fired"]

    def test_a_dip_below_the_threshold_restarts_the_timer(self, platform, make_rule):
        platform.rules.save(make_rule("temp > 30", for_seconds=60))
        base = now_ms()
        push(platform, "D1", {"temp": 35}, ts=base)
        platform.engine.evaluate_device("D1", reference_ms=base)

        push(platform, "D1", {"temp": 10}, ts=base + 10_000)
        platform.engine.evaluate_device("D1", reference_ms=base + 10_000)

        push(platform, "D1", {"temp": 35}, ts=base + 20_000)
        platform.engine.evaluate_device("D1", reference_ms=base + 20_000)
        # 61s after the *original* rise, but only 41s of continuous breach.
        outcomes = platform.engine.evaluate_device("D1", reference_ms=base + 61_000)
        assert [o.event for o in outcomes] == ["pending"]

    def test_cooldown_suppresses_immediate_reflaring(self, platform, make_rule):
        platform.rules.save(make_rule("temp > 30", cooldown_seconds=600))
        base = now_ms()

        push(platform, "D1", {"temp": 35}, ts=base)
        platform.engine.evaluate_device("D1", reference_ms=base)

        push(platform, "D1", {"temp": 10}, ts=base + 1000)
        assert [o.event for o in platform.engine.evaluate_device("D1", reference_ms=base + 1000)] == [
            "resolved"
        ]

        push(platform, "D1", {"temp": 35}, ts=base + 2000)
        assert platform.engine.evaluate_device("D1", reference_ms=base + 2000) == []

        push(platform, "D1", {"temp": 35}, ts=base + 601_000)
        assert [
            o.event for o in platform.engine.evaluate_device("D1", reference_ms=base + 601_000)
        ] == ["fired"]


class TestResolution:
    def test_condition_clearing_resolves_the_alert(self, platform, make_rule):
        platform.rules.save(make_rule("temp > 30"))
        push(platform, "D1", {"temp": 35})
        platform.engine.evaluate_device("D1")

        push(platform, "D1", {"temp": 20})
        outcomes = platform.engine.evaluate_device("D1")
        assert [o.event for o in outcomes] == ["resolved"]
        assert platform.alerts.list(state="firing") == []

    def test_open_alerts_survive_an_engine_restart(self, platform, make_rule):
        from aether.rules.engine import RuleEngine

        platform.rules.save(make_rule("temp > 30"))
        push(platform, "D1", {"temp": 35})
        platform.engine.evaluate_device("D1")

        restarted = RuleEngine(
            rules=platform.rules,
            alerts=platform.alerts,
            devices=platform.devices,
            telemetry=platform.telemetry,
        )
        push(platform, "D1", {"temp": 10})
        assert [o.event for o in restarted.evaluate_device("D1")] == ["resolved"]


class TestWindowsAndLiveness:
    def test_window_functions_read_stored_history(self, platform, make_rule):
        platform.rules.save(make_rule("avg(co2, 300) > 1000"))
        base = now_ms()
        for index, value in enumerate([900, 1100, 1300]):
            push(platform, "D1", {"co2": value}, ts=base - (2 - index) * 10_000)
        assert [o.event for o in platform.engine.evaluate_device("D1", reference_ms=base)] == ["fired"]

    def test_offline_devices_trigger_liveness_rules(self, platform, make_rule):
        platform.rules.save(make_rule("not online", severity="warning"))
        stale = now_ms() - 500_000
        push(platform, "D1", {"temp": 20}, ts=stale)
        outcomes = platform.engine.evaluate_device("D1")
        assert [o.event for o in outcomes] == ["fired"]


class TestActions:
    def test_actions_are_dispatched_on_fire_and_resolve(self, platform, make_rule):
        published = []
        dispatcher = ActionDispatcher(publisher=lambda t, p, r: published.append((t, p, r)))
        platform.engine.dispatcher = dispatcher

        platform.rules.save(
            make_rule(
                "temp > 30",
                actions=[
                    {"type": "mqtt", "topic": "aether/dev/{device_id}/cmd", "payload": {"alarm": True}},
                    {"type": "log", "when": "resolved"},
                ],
            )
        )
        push(platform, "D1", {"temp": 35})
        platform.engine.evaluate_device("D1")
        dispatcher._pool.shutdown(wait=True)

        assert published == [("aether/dev/D1/cmd", '{"alarm": true}', False)]

    def test_a_failing_action_does_not_break_alerting(self, platform, make_rule):
        dispatcher = ActionDispatcher(publisher=None)  # mqtt action will raise
        platform.engine.dispatcher = dispatcher
        platform.rules.save(make_rule("temp > 30", actions=[{"type": "mqtt", "topic": "x"}]))

        push(platform, "D1", {"temp": 35})
        assert [o.event for o in platform.engine.evaluate_device("D1")] == ["fired"]
        dispatcher._pool.shutdown(wait=True)
        assert dispatcher.history[-1]["ok"] is False


class TestSweep:
    """A silent device sends nothing, so only the sweep can flag it."""

    def test_the_sweep_fires_a_liveness_rule_without_any_traffic(self, platform, make_rule):
        platform.rules.save(make_rule("not online", name="quiet"))
        push(platform, "D1", {"temp": 20}, ts=now_ms() - 500_000)

        platform.settings.rule_sweep_seconds = 0.2
        platform.ingest.start()
        try:
            deadline = time.time() + 5
            while time.time() < deadline and not platform.alerts.list(state="firing"):
                time.sleep(0.05)
            assert platform.alerts.list(state="firing"), "sweep never evaluated the device"
        finally:
            platform.ingest.stop()

    def test_the_sweep_is_disabled_at_zero(self, platform):
        platform.ingest.start()
        try:
            names = [thread.name for thread in threading.enumerate()]
            assert "aether-rule-sweep" not in names
        finally:
            platform.ingest.stop()


class TestPreview:
    def test_preview_reports_the_snapshot(self, platform):
        push(platform, "D1", {"temp": 35, "rh": 40})
        result = platform.engine.preview("temp > 30", "D1")
        assert result["matches"] is True
        assert result["snapshot"] == {"temp": 35.0}

    def test_preview_of_an_unknown_device_raises(self, platform):
        try:
            platform.engine.preview("temp > 1", "nope")
        except KeyError:
            return
        raise AssertionError("expected KeyError")
