"""Telemetry ingest over HTTP plus read-back for charts."""

from __future__ import annotations

from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException, Query

from ..models import Frame, now_ms
from .platform import Platform, get_platform
from .schemas import FrameIn

router = APIRouter(prefix="/api/telemetry", tags=["telemetry"])


@router.post("", status_code=202)
def push_frame(body: FrameIn, platform: Platform = Depends(get_platform)) -> Dict[str, Any]:
    """HTTP uplink for devices that cannot speak MQTT."""

    if not body.metrics:
        raise HTTPException(status_code=400, detail="frame contains no metrics")
    frame = Frame(
        device_id=body.device_id,
        ts=body.ts or now_ms(),
        metrics={str(k): float(v) for k, v in body.metrics.items()},
        quality=max(0, min(100, body.quality)),
        meta=body.meta,
    )
    return platform.ingest.ingest_frame(frame)


@router.post("/batch", status_code=202)
def push_batch(
    frames: List[FrameIn], platform: Platform = Depends(get_platform)
) -> Dict[str, Any]:
    accepted = 0
    stored = 0
    for body in frames:
        if not body.metrics:
            continue
        result = platform.ingest.ingest_frame(
            Frame(
                device_id=body.device_id,
                ts=body.ts or now_ms(),
                metrics={str(k): float(v) for k, v in body.metrics.items()},
                quality=max(0, min(100, body.quality)),
                meta=body.meta,
            )
        )
        accepted += 1
        stored += int(result.get("stored", 0))
    return {"accepted": accepted, "stored": stored}


@router.get("/{device_id}/latest")
def latest(device_id: str, platform: Platform = Depends(get_platform)) -> Dict[str, Any]:
    if platform.devices.get(device_id) is None:
        raise HTTPException(status_code=404, detail="unknown device")
    return {
        "device_id": device_id,
        "metrics": {
            metric: reading.to_dict()
            for metric, reading in platform.telemetry.latest(device_id).items()
        },
    }


@router.get("/{device_id}/series")
def series(
    device_id: str,
    metric: str = Query(..., min_length=1),
    minutes: int = Query(60, ge=1, le=60 * 24 * 90),
    limit: int = Query(2000, ge=1, le=20000),
    rollup: bool = Query(False, description="return minute buckets instead of raw samples"),
    platform: Platform = Depends(get_platform),
) -> Dict[str, Any]:
    if platform.devices.get(device_id) is None:
        raise HTTPException(status_code=404, detail="unknown device")
    since = now_ms() - minutes * 60_000

    if rollup:
        points = platform.telemetry.buckets(device_id, metric, since)
        return {"device_id": device_id, "metric": metric, "rollup": True, "points": points}

    readings = platform.telemetry.series(device_id, metric, since=since, limit=limit)
    return {
        "device_id": device_id,
        "metric": metric,
        "rollup": False,
        "points": [{"ts": r.ts, "value": r.value, "quality": r.quality} for r in readings],
    }


@router.get("/{device_id}/metrics")
def metrics(device_id: str, platform: Platform = Depends(get_platform)) -> Dict[str, Any]:
    if platform.devices.get(device_id) is None:
        raise HTTPException(status_code=404, detail="unknown device")
    return {"device_id": device_id, "metrics": platform.telemetry.metrics(device_id)}


@router.delete("/prune")
def prune(
    older_than_days: int = Query(30, ge=1, le=3650),
    platform: Platform = Depends(get_platform),
) -> Dict[str, Any]:
    cutoff = now_ms() - older_than_days * 86_400_000
    removed = platform.telemetry.prune(cutoff)
    return {"removed": removed, "cutoff": cutoff}
