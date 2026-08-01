"""The ingest pipeline.

``MQTT frame -> decode -> persist -> evaluate rules -> broadcast``

The service is transport-agnostic: :meth:`IngestService.handle_message` is what
the MQTT bridge calls, while :meth:`IngestService.ingest_frame` is what the REST
endpoint, the simulator and the tests call.  Both share the same path.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from ..config import Settings
from ..models import Frame, now_ms
from ..rules.engine import RuleEngine, RuleOutcome
from ..storage.repositories import (
    AlertRepository,
    DeviceRepository,
    RuleRepository,
    TelemetryRepository,
)
from .decoder import DecodeError, decode_payload, decode_status, parse_topic
from .mqtt_client import MqttBridge, MqttUnavailable

log = logging.getLogger("aether.ingest.service")

Listener = Callable[[str, Dict[str, Any]], None]  # event name, payload


class IngestService:
    """Wires storage, rules and MQTT together and exposes runtime stats."""

    def __init__(
        self,
        settings: Settings,
        devices: DeviceRepository,
        telemetry: TelemetryRepository,
        rules: RuleRepository,
        alerts: AlertRepository,
        engine: RuleEngine,
        bridge: Optional[MqttBridge] = None,
    ):
        self.settings = settings
        self.devices = devices
        self.telemetry = telemetry
        self.rules = rules
        self.alerts = alerts
        self.engine = engine
        self.bridge = bridge or MqttBridge(settings.mqtt, on_message=self.handle_message)
        self.bridge.on_message = self.handle_message

        self._listeners: List[Listener] = []
        self._lock = threading.Lock()
        self._last_eval: Dict[str, float] = {}
        self._retention_thread: Optional[threading.Thread] = None
        self._sweep_thread: Optional[threading.Thread] = None
        self._stop = threading.Event()

        self.stats: Dict[str, Any] = {
            "frames": 0,
            "readings": 0,
            "decode_errors": 0,
            "alerts_fired": 0,
            "alerts_resolved": 0,
            "started_at": now_ms(),
            "last_frame_at": None,
        }

        self.engine.on_event = self._on_rule_event
        if self.engine.dispatcher.publisher is None:
            self.engine.dispatcher.publisher = self._publish_safe

    # -- listeners ----------------------------------------------------------

    def add_listener(self, listener: Listener) -> None:
        with self._lock:
            self._listeners.append(listener)

    def remove_listener(self, listener: Listener) -> None:
        with self._lock:
            if listener in self._listeners:
                self._listeners.remove(listener)

    def _emit(self, event: str, payload: Dict[str, Any]) -> None:
        with self._lock:
            listeners = list(self._listeners)
        for listener in listeners:
            try:
                listener(event, payload)
            except Exception:  # never let a websocket kill ingest
                log.exception("listener failed for event %s", event)

    # -- lifecycle ----------------------------------------------------------

    def start(self) -> None:
        self.bridge.start([self.settings.mqtt.uplink_filter])
        self._stop.clear()
        if self.settings.retention_days > 0 and self._retention_thread is None:
            thread = threading.Thread(target=self._retention_loop, name="aether-retention", daemon=True)
            thread.start()
            self._retention_thread = thread
        if self.settings.rule_sweep_seconds > 0 and self._sweep_thread is None:
            thread = threading.Thread(target=self._sweep_loop, name="aether-rule-sweep", daemon=True)
            thread.start()
            self._sweep_thread = thread

    def stop(self) -> None:
        self._stop.set()
        self.bridge.stop()
        self.engine.dispatcher.close()

    def _sweep_loop(self) -> None:
        """Periodically re-evaluate every device.

        Rules are normally evaluated when a frame arrives, which means a rule
        about *absence* -- ``not online``, ``age(temp) > 300``, ``count(...)``
        -- would never get a chance to fire: the device that should trigger it
        is precisely the one that has stopped sending.  This sweep closes that
        gap, and also lets window-based alerts resolve once their window has
        moved on.
        """

        while not self._stop.wait(self.settings.rule_sweep_seconds):
            try:
                self.engine.evaluate_all()
            except Exception:
                log.exception("rule sweep failed")

    def _retention_loop(self) -> None:
        while not self._stop.wait(self.settings.retention_sweep_seconds):
            try:
                cutoff = now_ms() - self.settings.retention_days * 86_400_000
                removed = self.telemetry.prune(cutoff)
                if removed:
                    log.info("retention sweep removed %d telemetry rows", removed)
            except Exception:
                log.exception("retention sweep failed")

    # -- inbound ------------------------------------------------------------

    def handle_message(self, topic: str, payload: bytes, retained: bool = False) -> None:
        parts = parse_topic(topic, self.settings.mqtt.topic_root)
        if parts is None:
            return

        if parts.channel == "status":
            self._handle_status(parts.device_id, payload)
            return
        if parts.channel not in ("telemetry", "data", "up"):
            log.debug("ignoring channel %s on %s", parts.channel, topic)
            return

        try:
            frame = decode_payload(payload, parts.device_id)
        except DecodeError as exc:
            self.stats["decode_errors"] += 1
            log.warning("decode failed on %s: %s", topic, exc)
            self._emit("decode_error", {"topic": topic, "error": str(exc)})
            return
        self.ingest_frame(frame)

    def _handle_status(self, device_id: str, payload: bytes) -> None:
        status = decode_status(payload)
        self.devices.ensure(device_id)
        patch: Dict[str, Any] = {"status": status}
        if "fw" in status or "firmware" in status:
            patch["firmware"] = status.get("fw") or status.get("firmware")
        self.devices.update_meta(device_id, patch)
        self._emit("device_status", {"device_id": device_id, "status": status})

    def ingest_frame(self, frame: Frame) -> Dict[str, Any]:
        """Persist one frame and run the rules that watch its device."""

        device = self.devices.ensure(frame.device_id)
        readings = frame.readings()
        stored = self.telemetry.insert(readings)
        self.devices.touch(frame.device_id, frame.ts)

        if frame.meta:
            interesting = {
                key: value
                for key, value in frame.meta.items()
                if key in ("fw", "firmware", "ip", "ssid", "model", "site", "zone")
            }
            if interesting:
                self.devices.update_meta(frame.device_id, interesting)

        self.stats["frames"] += 1
        self.stats["readings"] += stored
        self.stats["last_frame_at"] = frame.ts

        payload = frame.to_dict()
        payload["device_name"] = device.name or device.device_id
        self._emit("telemetry", payload)

        outcomes = self._maybe_evaluate(frame.device_id)
        return {"stored": stored, "outcomes": [o.to_dict() for o in outcomes]}

    def _maybe_evaluate(self, device_id: str) -> List[RuleOutcome]:
        """Throttle rule evaluation so a chatty device cannot spin the CPU."""

        now = time.monotonic()
        last = self._last_eval.get(device_id, 0.0)
        if now - last < self.settings.rule_eval_min_interval:
            return []
        self._last_eval[device_id] = now
        try:
            return self.engine.evaluate_device(device_id)
        except Exception:
            log.exception("rule evaluation failed for %s", device_id)
            return []

    def _on_rule_event(self, outcome: RuleOutcome) -> None:
        if outcome.event == "fired":
            self.stats["alerts_fired"] += 1
        elif outcome.event == "resolved":
            self.stats["alerts_resolved"] += 1
        self._emit("alert", outcome.to_dict())
        if outcome.alert is not None:
            self._publish_safe(
                self.settings.mqtt.topic("sys", "alerts"),
                json.dumps({"event": outcome.event, "alert": outcome.alert.to_dict()}),
                False,
            )

    # -- outbound -----------------------------------------------------------

    def _publish_safe(self, topic: str, payload: str, retain: bool = False) -> bool:
        try:
            return self.bridge.publish(topic, payload, retain)
        except MqttUnavailable:
            return False
        except Exception:
            log.exception("publish to %s failed", topic)
            return False

    def send_command(self, device_id: str, command: Dict[str, Any]) -> bool:
        topic = self.settings.mqtt.topic("dev", device_id, "cmd")
        return self._publish_safe(topic, json.dumps(command), False)

    def publish_directory(self) -> bool:
        """Publish a retained roster so late-joining clients can bootstrap."""

        roster = [
            device.to_dict(self.settings.offline_after_seconds) for device in self.devices.list()
        ]
        return self._publish_safe(
            self.settings.mqtt.topic("sys", "directory"), json.dumps(roster), True
        )

    # -- diagnostics --------------------------------------------------------

    def health(self) -> Dict[str, Any]:
        devices = self.devices.list()
        online = sum(1 for d in devices if d.is_online(self.settings.offline_after_seconds))
        return {
            "status": "ok",
            "uptime_ms": now_ms() - self.stats["started_at"],
            "mqtt": self.bridge.status(),
            "devices": {"total": len(devices), "online": online},
            "alerts": self.alerts.counts_by_severity(),
            "telemetry_rows": self.telemetry.count(),
            "stats": dict(self.stats),
        }
