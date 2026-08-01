"""Payload and topic decoding."""

from __future__ import annotations

import json

import pytest

from aether.ingest.decoder import DecodeError, decode_payload, decode_status, parse_topic


class TestParseTopic:
    def test_splits_a_device_topic(self):
        parts = parse_topic("aether/dev/ESP-01/telemetry")
        assert parts is not None
        assert parts.device_id == "ESP-01"
        assert parts.channel == "telemetry"

    def test_keeps_trailing_segments(self):
        parts = parse_topic("aether/dev/ESP-01/telemetry/raw/v2")
        assert parts.rest == ("raw", "v2")

    @pytest.mark.parametrize(
        "topic",
        ["aether/sys/alerts", "other/dev/ESP-01/telemetry", "aether/dev/ESP-01", ""],
    )
    def test_ignores_foreign_topics(self, topic):
        assert parse_topic(topic) is None

    def test_honours_a_custom_root(self):
        assert parse_topic("plant/dev/A/telemetry", root="plant") is not None
        assert parse_topic("plant/dev/A/telemetry", root="aether") is None


class TestDecodePayload:
    def test_canonical_shape(self):
        payload = json.dumps({"ts": 1_712_345_678_000, "metrics": {"temp": 22.4, "rh": 51}})
        frame = decode_payload(payload, "ESP-01")
        assert frame.ts == 1_712_345_678_000
        assert frame.metrics == {"temp": 22.4, "rh": 51.0}

    def test_flat_shape_is_timestamped_on_arrival(self):
        frame = decode_payload(b'{"temp": 22.4, "rssi": -67}', "ESP-01", received_ms=1000)
        assert frame.ts == 1000
        assert frame.metrics == {"temp": 22.4, "rssi": -67.0}

    def test_bare_number_uses_the_default_metric(self):
        frame = decode_payload("23.75", "ESP-01", default_metric="temp")
        assert frame.metrics == {"temp": 23.75}

    def test_key_value_string(self):
        frame = decode_payload("temp=21.5,rh=44", "ESP-01")
        assert frame.metrics == {"temp": 21.5, "rh": 44.0}

    def test_non_numeric_fields_become_metadata(self):
        frame = decode_payload('{"temp": 20, "fw": "1.2.3", "ip": "10.0.0.5"}', "ESP-01")
        assert frame.metrics == {"temp": 20.0}
        assert frame.meta == {"fw": "1.2.3", "ip": "10.0.0.5"}

    def test_booleans_become_numbers(self):
        frame = decode_payload('{"door_open": true}', "ESP-01")
        assert frame.metrics == {"door_open": 1.0}

    def test_seconds_timestamps_are_normalised_to_ms(self):
        frame = decode_payload('{"ts": 1712345678, "temp": 1}', "ESP-01")
        assert frame.ts == 1_712_345_678_000

    def test_quality_is_clamped(self):
        assert decode_payload('{"q": 400, "temp": 1}', "ESP-01").quality == 100
        assert decode_payload('{"q": -5, "temp": 1}', "ESP-01").quality == 0

    def test_nan_and_infinity_are_rejected_as_metrics(self):
        frame = decode_payload('{"temp": "NaN", "rh": 40}', "ESP-01")
        assert "temp" not in frame.metrics
        assert frame.metrics["rh"] == 40.0

    @pytest.mark.parametrize("payload", ["", "   ", "not json at all", "[1, 2, 3]"])
    def test_unusable_payloads_raise(self, payload):
        with pytest.raises(DecodeError):
            decode_payload(payload, "ESP-01")

    def test_readings_inherit_the_frame_timestamp(self):
        frame = decode_payload('{"ts": 1712345678000, "a": 1, "b": 2}', "ESP-01")
        readings = frame.readings()
        assert len(readings) == 2
        assert {r.ts for r in readings} == {1_712_345_678_000}


class TestDecodeStatus:
    def test_json_object(self):
        assert decode_status('{"online": true, "fw": "1.0"}') == {"online": True, "fw": "1.0"}

    @pytest.mark.parametrize("raw,expected", [("online", True), ("offline", False), ("1", True)])
    def test_bare_words(self, raw, expected):
        assert decode_status(raw)["online"] is expected

    def test_empty_payload_means_offline(self):
        assert decode_status(b"") == {"online": False}
