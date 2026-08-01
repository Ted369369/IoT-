"""Plain dataclasses shared by every layer.

These are intentionally free of FastAPI/pydantic imports so the storage and
rules layers stay usable without the web stack installed.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

Severity = str  # "info" | "warning" | "critical"
SEVERITIES = ("info", "warning", "critical")


def now_ms() -> int:
    """Current wall-clock time in milliseconds since the epoch."""

    return int(time.time() * 1000)


@dataclass
class Device:
    device_id: str
    name: str = ""
    kind: str = "sensor"
    firmware: str = ""
    twin_node: str = ""
    created_at: int = field(default_factory=now_ms)
    last_seen: Optional[int] = None
    meta: Dict[str, Any] = field(default_factory=dict)

    def is_online(self, offline_after_seconds: int, reference_ms: Optional[int] = None) -> bool:
        if self.last_seen is None:
            return False
        reference = now_ms() if reference_ms is None else reference_ms
        return (reference - self.last_seen) <= offline_after_seconds * 1000

    def to_dict(self, offline_after_seconds: int = 90) -> Dict[str, Any]:
        return {
            "device_id": self.device_id,
            "name": self.name or self.device_id,
            "kind": self.kind,
            "firmware": self.firmware,
            "twin_node": self.twin_node,
            "created_at": self.created_at,
            "last_seen": self.last_seen,
            "online": self.is_online(offline_after_seconds),
            "meta": self.meta,
        }


@dataclass
class Reading:
    """A single ``(device, metric, value)`` sample."""

    device_id: str
    metric: str
    value: float
    ts: int = field(default_factory=now_ms)
    quality: int = 100

    def to_dict(self) -> Dict[str, Any]:
        return {
            "device_id": self.device_id,
            "metric": self.metric,
            "value": self.value,
            "ts": self.ts,
            "quality": self.quality,
        }


@dataclass
class Frame:
    """One decoded uplink message: several metrics sharing a timestamp."""

    device_id: str
    ts: int
    metrics: Dict[str, float] = field(default_factory=dict)
    quality: int = 100
    meta: Dict[str, Any] = field(default_factory=dict)

    def readings(self) -> List[Reading]:
        return [
            Reading(device_id=self.device_id, metric=name, value=value, ts=self.ts, quality=self.quality)
            for name, value in self.metrics.items()
        ]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "device_id": self.device_id,
            "ts": self.ts,
            "metrics": self.metrics,
            "quality": self.quality,
            "meta": self.meta,
        }


@dataclass
class Rule:
    """A stored alert rule.

    ``target`` is an fnmatch pattern over device ids (``*`` matches every
    device).  ``expression`` is evaluated by :mod:`aether.rules.expressions`
    against the device's most recent metric values.
    """

    rule_id: str
    name: str
    expression: str
    target: str = "*"
    severity: Severity = "warning"
    enabled: bool = True
    for_seconds: int = 0
    cooldown_seconds: int = 300
    message: str = ""
    actions: List[Dict[str, Any]] = field(default_factory=list)
    created_at: int = field(default_factory=now_ms)
    updated_at: int = field(default_factory=now_ms)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "name": self.name,
            "expression": self.expression,
            "target": self.target,
            "severity": self.severity,
            "enabled": self.enabled,
            "for_seconds": self.for_seconds,
            "cooldown_seconds": self.cooldown_seconds,
            "message": self.message,
            "actions": self.actions,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass
class Alert:
    alert_id: str
    rule_id: str
    device_id: str
    severity: Severity
    message: str
    started_at: int = field(default_factory=now_ms)
    resolved_at: Optional[int] = None
    value: Optional[float] = None
    context: Dict[str, Any] = field(default_factory=dict)

    @property
    def state(self) -> str:
        return "resolved" if self.resolved_at else "firing"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "alert_id": self.alert_id,
            "rule_id": self.rule_id,
            "device_id": self.device_id,
            "severity": self.severity,
            "message": self.message,
            "state": self.state,
            "started_at": self.started_at,
            "resolved_at": self.resolved_at,
            "value": self.value,
            "context": self.context,
        }
