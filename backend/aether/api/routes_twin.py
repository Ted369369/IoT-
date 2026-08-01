"""The digital-twin scene, enriched with live device state."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException

from .platform import Platform, get_platform

router = APIRouter(prefix="/api/twin", tags=["twin"])


def _require_twin(platform: Platform):
    twin = platform.twin
    if twin is None:
        raise HTTPException(
            status_code=503, detail="twin model unavailable: {0}".format(platform.twin_error)
        )
    return twin


@router.get("")
def get_twin(platform: Platform = Depends(get_platform)) -> Dict[str, Any]:
    twin = _require_twin(platform)
    payload = twin.to_dict()
    payload["issues"] = twin.validate()
    return payload


@router.get("/state")
def get_state(platform: Platform = Depends(get_platform)) -> Dict[str, Any]:
    """Everything the dashboard needs for a cold start, in one round trip."""

    twin = _require_twin(platform)
    offline_after = platform.settings.offline_after_seconds
    devices = platform.devices.list()

    latest: Dict[str, Any] = {}
    for device in devices:
        latest[device.device_id] = {
            metric: reading.to_dict()
            for metric, reading in platform.telemetry.latest(device.device_id).items()
        }

    return {
        "twin": twin.to_dict(),
        "placements": twin.bind(devices, offline_after),
        "devices": [d.to_dict(offline_after) for d in devices],
        "latest": latest,
        "alerts": [a.to_dict() for a in platform.alerts.list(state="firing", limit=200)],
        "rules": [r.to_dict() for r in platform.rules.list()],
        "health": platform.health(),
    }


@router.post("/reload")
def reload_twin(platform: Platform = Depends(get_platform)) -> Dict[str, Any]:
    twin = platform.reload_twin()
    if twin is None:
        raise HTTPException(status_code=400, detail=platform.twin_error)
    return {"reloaded": True, "nodes": len(twin.nodes), "issues": twin.validate()}
