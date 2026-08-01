"""End-to-end HTTP tests against a real (temporary) platform."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from aether.api.app import create_app


@pytest.fixture()
def client(platform):
    app = create_app(platform=platform, settings=platform.settings)
    with TestClient(app) as test_client:
        yield test_client


def seed_frame(client, device_id="D1", **metrics):
    return client.post("/api/telemetry", json={"device_id": device_id, "metrics": metrics})


class TestSystem:
    def test_health(self, client):
        response = client.get("/api/health")
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "ok"
        assert "mqtt" in body and "twin" in body

    def test_openapi_is_served(self, client):
        assert client.get("/openapi.json").status_code == 200


class TestTelemetry:
    def test_uplink_auto_registers_the_device(self, client):
        assert seed_frame(client, temp=21.5).status_code == 202
        devices = client.get("/api/devices").json()
        assert devices["count"] == 1
        assert devices["devices"][0]["device_id"] == "D1"

    def test_uplink_without_metrics_is_rejected(self, client):
        response = client.post("/api/telemetry", json={"device_id": "D1", "metrics": {}})
        assert response.status_code == 400

    def test_latest_reflects_the_newest_frame(self, client):
        seed_frame(client, temp=20)
        seed_frame(client, temp=26)
        body = client.get("/api/telemetry/D1/latest").json()
        assert body["metrics"]["temp"]["value"] == 26

    def test_series_returns_points(self, client):
        for value in (1, 2, 3):
            seed_frame(client, temp=value)
        body = client.get("/api/telemetry/D1/series?metric=temp&minutes=60").json()
        assert [point["value"] for point in body["points"]] == [1, 2, 3]

    def test_rollup_series(self, client):
        seed_frame(client, temp=10)
        seed_frame(client, temp=30)
        body = client.get("/api/telemetry/D1/series?metric=temp&minutes=60&rollup=true").json()
        assert body["rollup"] is True
        assert body["points"][0]["avg"] == 20

    def test_batch_uplink(self, client):
        response = client.post(
            "/api/telemetry/batch",
            json=[
                {"device_id": "A", "metrics": {"temp": 1}},
                {"device_id": "B", "metrics": {"temp": 2, "rh": 3}},
            ],
        )
        assert response.status_code == 202
        assert response.json() == {"accepted": 2, "stored": 3}

    def test_series_for_an_unknown_device_is_404(self, client):
        assert client.get("/api/telemetry/nope/series?metric=temp").status_code == 404


class TestDevices:
    def test_create_and_fetch(self, client):
        created = client.post("/api/devices", json={"device_id": "D9", "name": "Nine"})
        assert created.status_code == 201
        assert client.get("/api/devices/D9").json()["name"] == "Nine"

    def test_duplicate_creation_is_409(self, client):
        client.post("/api/devices", json={"device_id": "D9"})
        assert client.post("/api/devices", json={"device_id": "D9"}).status_code == 409

    def test_patch_binds_a_twin_node(self, client):
        client.post("/api/devices", json={"device_id": "D9"})
        response = client.patch("/api/devices/D9", json={"twin_node": "N-1"})
        assert response.status_code == 200
        assert response.json()["twin_node"] == "N-1"

    def test_patch_rejects_an_unknown_twin_node(self, client):
        client.post("/api/devices", json={"device_id": "D9"})
        assert client.patch("/api/devices/D9", json={"twin_node": "N-NOPE"}).status_code == 400

    def test_delete(self, client):
        client.post("/api/devices", json={"device_id": "D9"})
        assert client.delete("/api/devices/D9").status_code == 204
        assert client.get("/api/devices/D9").status_code == 404

    def test_command_reports_broker_absence_instead_of_failing(self, client):
        client.post("/api/devices", json={"device_id": "D9"})
        response = client.post("/api/devices/D9/command", json={"command": {"identify": True}})
        assert response.status_code == 200
        assert response.json()["delivered"] is False


class TestRules:
    def test_create_and_list(self, client):
        response = client.post(
            "/api/rules", json={"name": "hot", "expression": "temp > 30", "severity": "warning"}
        )
        assert response.status_code == 201
        assert client.get("/api/rules").json()["count"] == 1

    def test_invalid_expression_is_rejected(self, client):
        response = client.post(
            "/api/rules", json={"name": "bad", "expression": "__import__('os')"}
        )
        assert response.status_code == 400
        assert "invalid expression" in response.json()["detail"]

    def test_invalid_severity_is_rejected(self, client):
        response = client.post(
            "/api/rules", json={"name": "bad", "expression": "temp > 1", "severity": "boom"}
        )
        assert response.status_code == 400

    def test_patch_and_delete(self, client):
        rule_id = client.post("/api/rules", json={"name": "hot", "expression": "temp > 30"}).json()[
            "rule_id"
        ]
        assert client.patch(f"/api/rules/{rule_id}", json={"enabled": False}).json()["enabled"] is False
        assert client.delete(f"/api/rules/{rule_id}").status_code == 204

    def test_preview(self, client):
        seed_frame(client, temp=35)
        response = client.post(
            "/api/rules/preview", json={"expression": "temp > 30", "device_id": "D1"}
        )
        assert response.json()["matches"] is True

    def test_function_catalogue(self, client):
        assert "window" in client.get("/api/rules/functions").json()["functions"]


class TestAlertFlow:
    def test_a_rule_fires_and_then_resolves(self, client):
        client.post(
            "/api/rules",
            json={"name": "hot", "expression": "temp > 30", "severity": "critical", "cooldown_seconds": 0},
        )
        seed_frame(client, temp=35)

        firing = client.get("/api/alerts?state=firing").json()
        assert firing["count"] == 1
        assert firing["alerts"][0]["severity"] == "critical"

        seed_frame(client, temp=20)
        assert client.get("/api/alerts?state=firing").json()["count"] == 0
        assert client.get("/api/alerts?state=resolved").json()["count"] == 1

    def test_manual_resolution(self, client):
        client.post("/api/rules", json={"name": "hot", "expression": "temp > 30"})
        seed_frame(client, temp=35)
        alert_id = client.get("/api/alerts?state=firing").json()["alerts"][0]["alert_id"]

        response = client.post(f"/api/alerts/{alert_id}/resolve")
        assert response.status_code == 200
        assert response.json()["state"] == "resolved"

    def test_resolving_an_unknown_alert_is_404(self, client):
        assert client.post("/api/alerts/nope/resolve").status_code == 404


class TestTwinEndpoints:
    def test_twin_is_served(self, client):
        body = client.get("/api/twin").json()
        assert body["site"]["name"] == "Test site"
        assert body["issues"] == []

    def test_state_bundles_everything_for_a_cold_start(self, client):
        seed_frame(client, temp=21)
        body = client.get("/api/twin/state").json()
        assert {"twin", "placements", "devices", "latest", "alerts", "rules", "health"} <= set(body)
        assert body["latest"]["D1"]["temp"]["value"] == 21

    def test_reload(self, client):
        assert client.post("/api/twin/reload").json()["reloaded"] is True


class TestLiveSocket:
    def test_snapshot_then_telemetry(self, client):
        client.post("/api/devices", json={"device_id": "D1"})
        with client.websocket_connect("/ws") as socket:
            first = socket.receive_json()
            assert first["event"] == "snapshot"
            assert first["data"]["devices"][0]["device_id"] == "D1"
