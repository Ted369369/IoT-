"""Shared fixtures: an isolated platform per test, no broker, no shared state."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from aether.api.platform import Platform  # noqa: E402
from aether.config import MqttSettings, Settings  # noqa: E402
from aether.models import Frame, Rule, now_ms  # noqa: E402
from aether.storage.repositories import new_id  # noqa: E402

TWIN_FIXTURE = {
    "site": {"name": "Test site", "units": "meters", "size": [40, 30]},
    "floors": [
        {"id": "F1", "name": "Ground", "elevation": 0, "height": 5},
        {"id": "F2", "name": "Upper", "elevation": 5, "height": 4},
    ],
    "zones": [
        {"id": "Z-A", "name": "Hall", "floor": "F1", "rect": [2, 2, 20, 16], "color": "#123456"},
        {"id": "Z-B", "name": "Office", "floor": "F2", "rect": [4, 4, 12, 10], "color": "#654321"},
    ],
    "nodes": [
        {"id": "N-1", "name": "Hall probe", "floor": "F1", "position": [10, 2, 8], "metrics": ["temp"]},
        {"id": "N-2", "name": "Office probe", "floor": "F2", "position": [8, 2, 8], "zone": "Z-B"},
    ],
    "assets": [
        {"id": "A-1", "name": "Machine", "floor": "F1", "position": [10, 1, 8], "size": [2, 2, 2]}
    ],
}


@pytest.fixture()
def twin_path(tmp_path: Path) -> Path:
    path = tmp_path / "twin_model.json"
    path.write_text(json.dumps(TWIN_FIXTURE), encoding="utf-8")
    return path


@pytest.fixture()
def settings(tmp_path: Path, twin_path: Path) -> Settings:
    return Settings(
        database_path=tmp_path / "aether.db",
        twin_model_path=twin_path,
        web_root=REPO_ROOT / "web",
        offline_after_seconds=90,
        retention_days=0,            # no retention thread in tests
        rule_sweep_seconds=0,        # no background rule sweep either
        rule_eval_min_interval=0.0,  # evaluate on every frame
        # Port 0 keeps the broker out of the picture entirely.
        mqtt=MqttSettings(host="127.0.0.1", port=0, topic_root="aether"),
    )


@pytest.fixture()
def platform(settings: Settings) -> Platform:
    instance = Platform(settings, start_mqtt=False)
    try:
        yield instance
    finally:
        instance.shutdown()


@pytest.fixture()
def make_frame():
    def _make(device_id: str, metrics: dict, ts: int = None, **meta) -> Frame:
        return Frame(device_id=device_id, ts=ts or now_ms(), metrics=metrics, meta=meta)

    return _make


@pytest.fixture()
def make_rule():
    def _make(expression: str, **overrides) -> Rule:
        defaults = dict(
            rule_id=new_id("rul"),
            name=overrides.pop("name", "test rule"),
            expression=expression,
            target=overrides.pop("target", "*"),
            severity=overrides.pop("severity", "warning"),
            for_seconds=overrides.pop("for_seconds", 0),
            cooldown_seconds=overrides.pop("cooldown_seconds", 0),
        )
        defaults.update(overrides)
        return Rule(**defaults)

    return _make
