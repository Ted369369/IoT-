"""The composition root.

:class:`Platform` builds every layer once and hands the wired object graph to
the API routes, the CLI and the tests.  Nothing else in the codebase constructs
repositories directly.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from ..config import Settings, get_settings
from ..ingest.mqtt_client import MqttBridge
from ..ingest.service import IngestService
from ..rules.actions import ActionDispatcher
from ..rules.engine import RuleEngine
from ..storage.database import Database
from ..storage.repositories import (
    AlertRepository,
    DeviceRepository,
    RuleRepository,
    TelemetryRepository,
)
from ..twin.scene import TwinModel, TwinValidationError, load_twin

log = logging.getLogger("aether.platform")


class Platform:
    """Owns the database handle and every service built on top of it."""

    def __init__(self, settings: Optional[Settings] = None, start_mqtt: bool = True):
        self.settings = settings or get_settings()
        self.db = Database(self.settings.database_path)

        self.devices = DeviceRepository(self.db)
        self.telemetry = TelemetryRepository(self.db)
        self.rules = RuleRepository(self.db)
        self.alerts = AlertRepository(self.db)

        self.dispatcher = ActionDispatcher(webhook_timeout=self.settings.webhook_timeout)
        self.engine = RuleEngine(
            rules=self.rules,
            alerts=self.alerts,
            devices=self.devices,
            telemetry=self.telemetry,
            dispatcher=self.dispatcher,
            offline_after_seconds=self.settings.offline_after_seconds,
        )
        self.bridge = MqttBridge(self.settings.mqtt)
        self.ingest = IngestService(
            settings=self.settings,
            devices=self.devices,
            telemetry=self.telemetry,
            rules=self.rules,
            alerts=self.alerts,
            engine=self.engine,
            bridge=self.bridge,
        )

        self._twin: Optional[TwinModel] = None
        self._twin_error: str = ""
        self.reload_twin()

        self._mqtt_started = False
        if start_mqtt:
            self.start()

    # -- lifecycle ----------------------------------------------------------

    def start(self) -> None:
        if self._mqtt_started:
            return
        self.ingest.start()
        self._mqtt_started = True

    def shutdown(self) -> None:
        try:
            self.ingest.stop()
        finally:
            self.db.close()

    # -- twin ---------------------------------------------------------------

    def reload_twin(self) -> Optional[TwinModel]:
        try:
            self._twin = load_twin(self.settings.twin_model_path)
            issues = self._twin.validate()
            self._twin_error = "; ".join(issues)
            if issues:
                log.warning("twin model has %d issue(s): %s", len(issues), self._twin_error)
        except TwinValidationError as exc:
            self._twin = None
            self._twin_error = str(exc)
            log.warning("twin model unavailable: %s", exc)
        return self._twin

    @property
    def twin(self) -> Optional[TwinModel]:
        return self._twin

    @property
    def twin_error(self) -> str:
        return self._twin_error

    # -- diagnostics --------------------------------------------------------

    def health(self) -> Dict[str, Any]:
        payload = self.ingest.health()
        payload["twin"] = {
            "loaded": self._twin is not None,
            "path": str(self.settings.twin_model_path),
            "issues": self._twin_error,
            "nodes": len(self._twin.nodes) if self._twin else 0,
        }
        payload["database"] = {"path": str(self.settings.database_path)}
        return payload


_platform: Optional[Platform] = None


def set_platform(platform: Optional[Platform]) -> None:
    global _platform
    _platform = platform


def get_platform() -> Platform:
    """FastAPI dependency -- returns the process-wide platform instance."""

    global _platform
    if _platform is None:
        _platform = Platform()
    return _platform
