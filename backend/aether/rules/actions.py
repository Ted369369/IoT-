"""Side effects fired when a rule changes state.

Actions are declared on a rule as JSON, e.g.::

    [{"type": "mqtt", "topic": "aether/dev/{device_id}/cmd", "payload": {"buzzer": true}},
     {"type": "webhook", "url": "https://hooks.example.com/aether"}]

Dispatch happens on a worker thread so a slow webhook can never stall ingest.
"""

from __future__ import annotations

import json
import logging
import threading
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Optional

from ..models import Alert

log = logging.getLogger("aether.rules.actions")

Publisher = Callable[[str, str, bool], None]  # topic, payload, retain


class ActionDispatcher:
    """Executes rule actions, isolating failures to a single action."""

    def __init__(
        self,
        publisher: Optional[Publisher] = None,
        webhook_timeout: float = 5.0,
        max_workers: int = 4,
    ):
        self.publisher = publisher
        self.webhook_timeout = webhook_timeout
        self._pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="aether-action")
        self._closed = False
        self._lock = threading.Lock()
        #: Recorded dispatches, handy for tests and the /api/alerts audit view.
        self.history: List[Dict[str, Any]] = []

    # -- public API ---------------------------------------------------------

    def dispatch(self, actions: List[Dict[str, Any]], alert: Alert, event: str) -> None:
        """Queue every action for ``alert``.  ``event`` is ``fired``/``resolved``."""

        for action in actions or []:
            if not isinstance(action, dict):
                continue
            when = str(action.get("when", "fired"))
            if when != "any" and when != event:
                continue
            with self._lock:
                if self._closed:
                    return
            self._pool.submit(self._run_one, action, alert, event)

    def close(self) -> None:
        with self._lock:
            self._closed = True
        self._pool.shutdown(wait=False)

    # -- handlers -----------------------------------------------------------

    def _run_one(self, action: Dict[str, Any], alert: Alert, event: str) -> None:
        kind = str(action.get("type", "log")).lower()
        try:
            handler = getattr(self, "_action_" + kind, None)
            if handler is None:
                log.warning("unknown action type %r on alert %s", kind, alert.alert_id)
                return
            handler(action, alert, event)
            self._record(kind, alert, event, ok=True, detail="")
        except Exception as exc:  # a bad action must not kill the worker
            log.warning("action %s failed for alert %s: %s", kind, alert.alert_id, exc)
            self._record(kind, alert, event, ok=False, detail=str(exc))

    def _record(self, kind: str, alert: Alert, event: str, ok: bool, detail: str) -> None:
        with self._lock:
            self.history.append(
                {
                    "type": kind,
                    "alert_id": alert.alert_id,
                    "rule_id": alert.rule_id,
                    "device_id": alert.device_id,
                    "event": event,
                    "ok": ok,
                    "detail": detail,
                }
            )
            if len(self.history) > 500:
                del self.history[: len(self.history) - 500]

    def _action_log(self, action: Dict[str, Any], alert: Alert, event: str) -> None:
        level = str(action.get("level", "warning")).upper()
        log.log(
            getattr(logging, level, logging.WARNING),
            "[%s] %s %s on %s: %s",
            event,
            alert.severity,
            alert.rule_id,
            alert.device_id,
            alert.message,
        )

    def _action_mqtt(self, action: Dict[str, Any], alert: Alert, event: str) -> None:
        if self.publisher is None:
            raise RuntimeError("no MQTT publisher is attached")
        topic = str(action.get("topic", "")).format(
            device_id=alert.device_id, rule_id=alert.rule_id, severity=alert.severity
        )
        if not topic:
            raise ValueError("mqtt action needs a topic")
        payload = action.get("payload", alert.to_dict())
        body = payload if isinstance(payload, str) else json.dumps(payload)
        self.publisher(topic, body, bool(action.get("retain", False)))

    def _action_webhook(self, action: Dict[str, Any], alert: Alert, event: str) -> None:
        url = str(action.get("url", ""))
        if not url.startswith(("http://", "https://")):
            raise ValueError("webhook action needs an http(s) url")
        body = json.dumps({"event": event, "alert": alert.to_dict()}).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={"Content-Type": "application/json", "User-Agent": "aether/0.1"},
        )
        for key, value in (action.get("headers") or {}).items():
            request.add_header(str(key), str(value))
        try:
            with urllib.request.urlopen(request, timeout=self.webhook_timeout) as response:
                response.read(4096)
        except urllib.error.URLError as exc:
            raise RuntimeError("webhook {0}: {1}".format(url, exc)) from exc
