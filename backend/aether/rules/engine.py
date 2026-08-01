"""The alert state machine.

For each ``(rule, device)`` pair the engine tracks whether the rule's condition
currently holds, how long it has held (``for_seconds`` debounce), and whether an
alert is already open.  Transitions produce :class:`RuleOutcome` records which
the caller can forward to MQTT, the WebSocket feed, or a test assertion.
"""

from __future__ import annotations

import fnmatch
import logging
import threading
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..models import Alert, Device, Rule, now_ms
from ..storage.repositories import (
    AlertRepository,
    DeviceRepository,
    RuleRepository,
    TelemetryRepository,
    new_id,
)
from .actions import ActionDispatcher
from .expressions import CompiledExpression, EvaluationContext, ExpressionError, compile_expression

log = logging.getLogger("aether.rules.engine")


@dataclass
class RuleOutcome:
    """What happened to one rule for one device during an evaluation pass."""

    rule_id: str
    device_id: str
    event: str  # "fired" | "resolved" | "pending" | "noop" | "error"
    alert: Optional[Alert] = None
    detail: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "device_id": self.device_id,
            "event": self.event,
            "alert": self.alert.to_dict() if self.alert else None,
            "detail": self.detail,
        }


@dataclass
class _PairState:
    pending_since: Optional[int] = None
    open_alert_id: Optional[str] = None
    last_fired_at: Optional[int] = None


class StorageContext(EvaluationContext):
    """Evaluation context backed by the telemetry table."""

    def __init__(
        self,
        telemetry: TelemetryRepository,
        device: Device,
        offline_after_seconds: int,
        reference_ms: Optional[int] = None,
    ):
        self.telemetry = telemetry
        self.device = device
        self.reference_ms = reference_ms or now_ms()
        latest = telemetry.latest(device.device_id)
        super().__init__(
            values={name: reading.value for name, reading in latest.items()},
            ages={
                name: max(0.0, (self.reference_ms - reading.ts) / 1000.0)
                for name, reading in latest.items()
            },
            online=device.is_online(offline_after_seconds, self.reference_ms),
            now_ms_value=self.reference_ms,
        )

    def aggregate(self, func: str, metric: str, seconds: float) -> Optional[float]:
        since = self.reference_ms - int(seconds * 1000)
        return self.telemetry.window_aggregate(self.device.device_id, metric, since, func)


class RuleEngine:
    """Compiles rules, evaluates them per device, and owns alert lifecycle."""

    def __init__(
        self,
        rules: RuleRepository,
        alerts: AlertRepository,
        devices: DeviceRepository,
        telemetry: TelemetryRepository,
        dispatcher: Optional[ActionDispatcher] = None,
        offline_after_seconds: int = 90,
        on_event: Optional[Callable[[RuleOutcome], None]] = None,
    ):
        self.rules = rules
        self.alerts = alerts
        self.devices = devices
        self.telemetry = telemetry
        self.dispatcher = dispatcher or ActionDispatcher()
        self.offline_after_seconds = offline_after_seconds
        self.on_event = on_event

        self._compiled: Dict[str, Tuple[int, CompiledExpression]] = {}
        self._state: Dict[Tuple[str, str], _PairState] = {}
        self._lock = threading.Lock()
        self._resume_open_alerts()

    # -- setup --------------------------------------------------------------

    def _resume_open_alerts(self) -> None:
        """Re-attach in-flight alerts after a restart so they can resolve."""

        for alert in self.alerts.list(state="firing", limit=1000):
            key = (alert.rule_id, alert.device_id)
            self._state[key] = _PairState(
                pending_since=alert.started_at,
                open_alert_id=alert.alert_id,
                last_fired_at=alert.started_at,
            )

    def _compiled_for(self, rule: Rule) -> CompiledExpression:
        cached = self._compiled.get(rule.rule_id)
        if cached is not None and cached[0] == rule.updated_at:
            return cached[1]
        compiled = compile_expression(rule.expression)
        self._compiled[rule.rule_id] = (rule.updated_at, compiled)
        return compiled

    def invalidate(self, rule_id: Optional[str] = None) -> None:
        with self._lock:
            if rule_id is None:
                self._compiled.clear()
            else:
                self._compiled.pop(rule_id, None)

    # -- evaluation ---------------------------------------------------------

    @staticmethod
    def targets(rule: Rule, device_id: str) -> bool:
        patterns = [p.strip() for p in rule.target.split(",") if p.strip()] or ["*"]
        return any(fnmatch.fnmatchcase(device_id, pattern) for pattern in patterns)

    def evaluate_device(self, device_id: str, reference_ms: Optional[int] = None) -> List[RuleOutcome]:
        device = self.devices.get(device_id)
        if device is None:
            return []
        reference = reference_ms or now_ms()
        context = StorageContext(self.telemetry, device, self.offline_after_seconds, reference)

        outcomes: List[RuleOutcome] = []
        for rule in self.rules.list(enabled_only=True):
            if not self.targets(rule, device_id):
                continue
            outcomes.append(self._evaluate_pair(rule, device, context, reference))
        return [o for o in outcomes if o.event != "noop"]

    def evaluate_all(self, reference_ms: Optional[int] = None) -> List[RuleOutcome]:
        outcomes: List[RuleOutcome] = []
        for device in self.devices.list():
            outcomes.extend(self.evaluate_device(device.device_id, reference_ms))
        return outcomes

    def _evaluate_pair(
        self, rule: Rule, device: Device, context: StorageContext, reference: int
    ) -> RuleOutcome:
        key = (rule.rule_id, device.device_id)
        with self._lock:
            state = self._state.setdefault(key, _PairState())

        try:
            compiled = self._compiled_for(rule)
            condition = compiled.matches(context)
        except ExpressionError as exc:
            log.warning("rule %s is invalid: %s", rule.rule_id, exc)
            return RuleOutcome(rule.rule_id, device.device_id, "error", detail=str(exc))

        if condition:
            return self._on_condition_true(rule, device, context, state, reference, key)
        return self._on_condition_false(rule, device, state, reference, key)

    def _on_condition_true(
        self,
        rule: Rule,
        device: Device,
        context: StorageContext,
        state: _PairState,
        reference: int,
        key: Tuple[str, str],
    ) -> RuleOutcome:
        if state.pending_since is None:
            state.pending_since = reference

        if state.open_alert_id is not None:
            return RuleOutcome(rule.rule_id, device.device_id, "noop")

        held_ms = reference - state.pending_since
        if held_ms < rule.for_seconds * 1000:
            return RuleOutcome(
                rule.rule_id,
                device.device_id,
                "pending",
                detail="held {0}s of {1}s".format(held_ms // 1000, rule.for_seconds),
            )

        if state.last_fired_at is not None:
            since_last = reference - state.last_fired_at
            if since_last < rule.cooldown_seconds * 1000:
                return RuleOutcome(
                    rule.rule_id,
                    device.device_id,
                    "noop",
                    detail="cooling down",
                )

        snapshot = {
            metric: context.metric(metric)
            for metric in sorted(self._compiled_for(rule).metrics)
            if context.metric(metric) is not None
        }
        primary = next(iter(snapshot.values()), None)
        alert = Alert(
            alert_id=new_id("alr"),
            rule_id=rule.rule_id,
            device_id=device.device_id,
            severity=rule.severity,
            message=self._render_message(rule, device, snapshot),
            started_at=reference,
            value=primary,
            context={"metrics": snapshot, "expression": rule.expression},
        )
        self.alerts.create(alert)
        state.open_alert_id = alert.alert_id
        state.last_fired_at = reference
        self.dispatcher.dispatch(rule.actions, alert, "fired")
        outcome = RuleOutcome(rule.rule_id, device.device_id, "fired", alert=alert)
        self._emit(outcome)
        return outcome

    def _on_condition_false(
        self,
        rule: Rule,
        device: Device,
        state: _PairState,
        reference: int,
        key: Tuple[str, str],
    ) -> RuleOutcome:
        state.pending_since = None
        if state.open_alert_id is None:
            return RuleOutcome(rule.rule_id, device.device_id, "noop")

        alert = self.alerts.resolve(state.open_alert_id, reference)
        state.open_alert_id = None
        if alert is None:
            return RuleOutcome(rule.rule_id, device.device_id, "noop")
        self.dispatcher.dispatch(rule.actions, alert, "resolved")
        outcome = RuleOutcome(rule.rule_id, device.device_id, "resolved", alert=alert)
        self._emit(outcome)
        return outcome

    @staticmethod
    def _render_message(rule: Rule, device: Device, snapshot: Dict[str, Any]) -> str:
        template = rule.message or "{rule} triggered on {device}"
        values = ", ".join("{0}={1:g}".format(k, v) for k, v in snapshot.items())
        try:
            return template.format(
                rule=rule.name,
                device=device.name or device.device_id,
                device_id=device.device_id,
                values=values,
                **snapshot
            )
        except (KeyError, IndexError, ValueError):
            return "{0} triggered on {1} ({2})".format(
                rule.name, device.name or device.device_id, values
            )

    def _emit(self, outcome: RuleOutcome) -> None:
        if self.on_event is None:
            return
        try:
            self.on_event(outcome)
        except Exception:  # a broken listener must not break alerting
            log.exception("rule event listener failed")

    # -- helpers ------------------------------------------------------------

    def preview(self, expression: str, device_id: str) -> Dict[str, Any]:
        """Dry-run an expression against a device -- powers the rule editor."""

        device = self.devices.get(device_id)
        if device is None:
            raise KeyError(device_id)
        compiled = compile_expression(expression)
        context = StorageContext(self.telemetry, device, self.offline_after_seconds)
        value = compiled.evaluate(context)
        return {
            "device_id": device_id,
            "expression": compiled.source,
            "metrics_used": sorted(compiled.metrics),
            "snapshot": {m: context.metric(m) for m in sorted(compiled.metrics)},
            "result": value,
            "matches": bool(value),
        }
