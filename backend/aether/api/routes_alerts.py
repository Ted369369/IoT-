"""Alert history and acknowledgement."""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from .platform import Platform, get_platform

router = APIRouter(prefix="/api/alerts", tags=["alerts"])


@router.get("")
def list_alerts(
    state: str = Query("all", pattern="^(all|firing|resolved)$"),
    device_id: Optional[str] = None,
    severity: Optional[str] = None,
    limit: int = Query(200, ge=1, le=2000),
    platform: Platform = Depends(get_platform),
) -> Dict[str, Any]:
    alerts = platform.alerts.list(state=state, device_id=device_id, severity=severity, limit=limit)
    return {
        "count": len(alerts),
        "by_severity": platform.alerts.counts_by_severity(),
        "alerts": [a.to_dict() for a in alerts],
    }


@router.post("/{alert_id}/resolve")
def resolve_alert(alert_id: str, platform: Platform = Depends(get_platform)) -> Dict[str, Any]:
    alert = platform.alerts.resolve(alert_id)
    if alert is None:
        raise HTTPException(status_code=404, detail="unknown alert")
    return alert.to_dict()


@router.get("/actions/history")
def action_history(
    limit: int = Query(100, ge=1, le=500), platform: Platform = Depends(get_platform)
) -> Dict[str, Any]:
    """Recent action dispatches -- shows whether webhooks actually landed."""

    history = platform.dispatcher.history[-limit:]
    return {"count": len(history), "history": list(reversed(history))}
