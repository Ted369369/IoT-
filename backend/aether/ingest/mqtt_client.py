"""Thin, reconnecting wrapper around paho-mqtt.

``paho-mqtt`` is an optional dependency: the API and dashboard run fine without
a broker (useful for demos and CI), and :class:`MqttBridge` reports that state
instead of crashing the process.
"""

from __future__ import annotations

import logging
import queue
import ssl
import threading
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..config import MqttSettings

log = logging.getLogger("aether.ingest.mqtt")

try:  # pragma: no cover - import guard
    import paho.mqtt.client as mqtt  # type: ignore

    PAHO_AVAILABLE = True
except ImportError:  # pragma: no cover - import guard
    mqtt = None  # type: ignore
    PAHO_AVAILABLE = False


class MqttUnavailable(RuntimeError):
    """Raised when an MQTT operation is attempted without paho-mqtt installed."""


MessageHandler = Callable[[str, bytes, bool], None]  # topic, payload, retained


class MqttBridge:
    """Owns one broker connection, fans messages out to registered handlers."""

    def __init__(self, settings: MqttSettings, on_message: Optional[MessageHandler] = None):
        self.settings = settings
        self.on_message = on_message
        self._client: Optional[Any] = None
        self._connected = threading.Event()
        self._should_run = False
        self._lock = threading.Lock()
        self._subscriptions: List[Tuple[str, int]] = []
        #: Populated when the broker is unreachable so /api/health can explain why.
        self.last_error: str = ""
        #: Outbound messages queued while disconnected.
        self._outbox: queue.Queue[Tuple[str, str, bool]] = queue.Queue(maxsize=1000)

    # -- lifecycle ----------------------------------------------------------

    @property
    def available(self) -> bool:
        return PAHO_AVAILABLE

    @property
    def connected(self) -> bool:
        return self._connected.is_set()

    def start(self, subscriptions: Optional[List[str]] = None) -> None:
        if self.settings.port <= 0:
            # Port 0 is the documented "run without a broker" switch: the API,
            # dashboard, HTTP uplink and rules all keep working.
            self.last_error = "MQTT disabled (port 0)"
            log.info("MQTT disabled by configuration")
            return
        if not PAHO_AVAILABLE:
            self.last_error = "paho-mqtt is not installed"
            log.warning("MQTT disabled: %s", self.last_error)
            return
        with self._lock:
            if self._should_run:
                return
            self._should_run = True

        client = mqtt.Client(client_id=self.settings.client_id, clean_session=True)
        if self.settings.username:
            client.username_pw_set(self.settings.username, self.settings.password or None)
        if self.settings.tls:
            client.tls_set(cert_reqs=ssl.CERT_REQUIRED, tls_version=ssl.PROTOCOL_TLS_CLIENT)
        client.on_connect = self._handle_connect
        client.on_disconnect = self._handle_disconnect
        client.on_message = self._handle_message
        client.reconnect_delay_set(min_delay=1, max_delay=60)

        self._subscriptions = [
            (topic, self.settings.qos)
            for topic in (subscriptions or [self.settings.uplink_filter])
        ]
        self._client = client

        try:
            client.connect_async(self.settings.host, self.settings.port, self.settings.keepalive)
            client.loop_start()
            log.info("MQTT connecting to %s:%s", self.settings.host, self.settings.port)
        except Exception as exc:
            self.last_error = str(exc)
            log.warning("MQTT connect failed: %s", exc)

    def stop(self) -> None:
        with self._lock:
            self._should_run = False
        client = self._client
        if client is not None:
            try:
                client.loop_stop()
                client.disconnect()
            except Exception:  # pragma: no cover - shutdown best effort
                pass
        self._connected.clear()
        self._client = None

    def wait_connected(self, timeout: float = 5.0) -> bool:
        return self._connected.wait(timeout)

    # -- publishing ---------------------------------------------------------

    def publish(self, topic: str, payload: str, retain: bool = False) -> bool:
        """Publish, buffering the message if the link is currently down."""

        if not PAHO_AVAILABLE or self._client is None:
            raise MqttUnavailable(self.last_error or "MQTT bridge is not running")
        if not self.connected:
            try:
                self._outbox.put_nowait((topic, payload, retain))
            except queue.Full:
                log.warning("MQTT outbox full, dropping message for %s", topic)
            return False
        info = self._client.publish(topic, payload, qos=self.settings.qos, retain=retain)
        return getattr(info, "rc", 0) == 0

    def _flush_outbox(self) -> None:
        while True:
            try:
                topic, payload, retain = self._outbox.get_nowait()
            except queue.Empty:
                return
            if self._client is not None:
                self._client.publish(topic, payload, qos=self.settings.qos, retain=retain)

    # -- paho callbacks -----------------------------------------------------

    def _handle_connect(self, client, userdata, flags, rc, properties=None) -> None:
        if rc != 0:
            self.last_error = "broker refused connection (rc={0})".format(rc)
            log.warning("MQTT %s", self.last_error)
            return
        self.last_error = ""
        self._connected.set()
        for topic, qos in self._subscriptions:
            client.subscribe(topic, qos=qos)
            log.info("MQTT subscribed to %s", topic)
        self._flush_outbox()

    def _handle_disconnect(self, client, userdata, rc, properties=None) -> None:
        self._connected.clear()
        if rc != 0 and self._should_run:
            log.warning("MQTT disconnected unexpectedly (rc=%s); paho will retry", rc)

    def _handle_message(self, client, userdata, message) -> None:
        if self.on_message is None:
            return
        try:
            self.on_message(message.topic, message.payload, bool(message.retain))
        except Exception:  # a bad frame must not kill the network loop
            log.exception("message handler failed for topic %s", message.topic)

    # -- diagnostics --------------------------------------------------------

    def status(self) -> Dict[str, Any]:
        return {
            "available": PAHO_AVAILABLE,
            "enabled": self.settings.port > 0,
            "connected": self.connected,
            "host": self.settings.host,
            "port": self.settings.port,
            "tls": self.settings.tls,
            "topic_root": self.settings.topic_root,
            "subscriptions": [topic for topic, _ in self._subscriptions],
            "queued": self._outbox.qsize(),
            "last_error": self.last_error,
        }
