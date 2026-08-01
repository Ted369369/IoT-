"""Persistence layer: schema management plus typed repositories."""

from .database import Database, connect, migrate
from .repositories import AlertRepository, DeviceRepository, RuleRepository, TelemetryRepository

__all__ = [
    "Database",
    "connect",
    "migrate",
    "DeviceRepository",
    "TelemetryRepository",
    "RuleRepository",
    "AlertRepository",
]
