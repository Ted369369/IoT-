"""CRUD for alert rules, plus a dry-run endpoint for the rule editor."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException

from ..models import SEVERITIES, Rule
from ..rules.expressions import ExpressionError, compile_expression, describe_functions
from ..storage.repositories import new_id
from .platform import Platform, get_platform
from .schemas import PreviewIn, RuleIn, RulePatch

router = APIRouter(prefix="/api/rules", tags=["rules"])


def _validate(expression: str, severity: str) -> None:
    if severity not in SEVERITIES:
        raise HTTPException(
            status_code=400, detail="severity must be one of {0}".format(", ".join(SEVERITIES))
        )
    try:
        compile_expression(expression)
    except ExpressionError as exc:
        raise HTTPException(status_code=400, detail="invalid expression: {0}".format(exc)) from exc


@router.get("")
def list_rules(platform: Platform = Depends(get_platform)) -> Dict[str, Any]:
    rules = platform.rules.list()
    return {"count": len(rules), "rules": [r.to_dict() for r in rules]}


@router.get("/functions")
def functions() -> Dict[str, Any]:
    """Documentation for the expression language, rendered by the editor."""

    return {"functions": describe_functions()}


@router.post("", status_code=201)
def create_rule(body: RuleIn, platform: Platform = Depends(get_platform)) -> Dict[str, Any]:
    _validate(body.expression, body.severity)
    rule = Rule(
        rule_id=new_id("rul"),
        name=body.name,
        expression=body.expression,
        target=body.target or "*",
        severity=body.severity,
        enabled=body.enabled,
        for_seconds=max(0, body.for_seconds),
        cooldown_seconds=max(0, body.cooldown_seconds),
        message=body.message,
        actions=body.actions,
    )
    stored = platform.rules.save(rule)
    platform.engine.invalidate(stored.rule_id)
    return stored.to_dict()


@router.get("/{rule_id}")
def get_rule(rule_id: str, platform: Platform = Depends(get_platform)) -> Dict[str, Any]:
    rule = platform.rules.get(rule_id)
    if rule is None:
        raise HTTPException(status_code=404, detail="unknown rule")
    payload = rule.to_dict()
    payload["open_alerts"] = [
        alert.to_dict()
        for alert in platform.alerts.list(state="firing", limit=100)
        if alert.rule_id == rule_id
    ]
    return payload


@router.patch("/{rule_id}")
def patch_rule(
    rule_id: str, body: RulePatch, platform: Platform = Depends(get_platform)
) -> Dict[str, Any]:
    rule = platform.rules.get(rule_id)
    if rule is None:
        raise HTTPException(status_code=404, detail="unknown rule")

    expression = body.expression if body.expression is not None else rule.expression
    severity = body.severity if body.severity is not None else rule.severity
    _validate(expression, severity)

    rule.expression = expression
    rule.severity = severity
    if body.name is not None:
        rule.name = body.name
    if body.target is not None:
        rule.target = body.target or "*"
    if body.enabled is not None:
        rule.enabled = body.enabled
    if body.for_seconds is not None:
        rule.for_seconds = max(0, body.for_seconds)
    if body.cooldown_seconds is not None:
        rule.cooldown_seconds = max(0, body.cooldown_seconds)
    if body.message is not None:
        rule.message = body.message
    if body.actions is not None:
        rule.actions = body.actions

    stored = platform.rules.save(rule)
    platform.engine.invalidate(rule_id)
    return stored.to_dict()


@router.delete("/{rule_id}", status_code=204)
def delete_rule(rule_id: str, platform: Platform = Depends(get_platform)) -> None:
    if not platform.rules.delete(rule_id):
        raise HTTPException(status_code=404, detail="unknown rule")
    platform.engine.invalidate(rule_id)


@router.post("/preview")
def preview(body: PreviewIn, platform: Platform = Depends(get_platform)) -> Dict[str, Any]:
    """Evaluate an unsaved expression against a real device's current state."""

    try:
        return platform.engine.preview(body.expression, body.device_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="unknown device") from exc
    except ExpressionError as exc:
        raise HTTPException(status_code=400, detail="invalid expression: {0}".format(exc)) from exc


@router.post("/evaluate")
def evaluate_now(platform: Platform = Depends(get_platform)) -> Dict[str, Any]:
    """Force an evaluation pass over every device (used by tests and cron)."""

    outcomes = platform.engine.evaluate_all()
    return {"outcomes": [o.to_dict() for o in outcomes]}
