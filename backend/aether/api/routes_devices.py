"""Device registry endpoints."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException

from ..models import Device
from .platform import Platform, get_platform
from .schemas import CommandIn, DeviceIn, DevicePatch

router = APIRouter(prefix="/api/devices", tags=["devices"])


@router.get("")
def list_devices(platform: Platform = Depends(get_platform)) -> Dict[str, Any]:
    offline_after = platform.settings.offline_after_seconds
    devices = platform.devices.list()
    return {
        "count": len(devices),
        "online": sum(1 for d in devices if d.is_online(offline_after)),
        "devices": [d.to_dict(offline_after) for d in devices],
    }


@router.post("", status_code=201)
def create_device(body: DeviceIn, platform: Platform = Depends(get_platform)) -> Dict[str, Any]:
    if platform.devices.get(body.device_id) is not None:
        raise HTTPException(status_code=409, detail="device already exists")
    device = Device(
        device_id=body.device_id,
        name=body.name or body.device_id,
        kind=body.kind,
        firmware=body.firmware,
        twin_node=body.twin_node,
        meta=body.meta,
    )
    stored = platform.devices.upsert(device)
    return stored.to_dict(platform.settings.offline_after_seconds)


@router.get("/{device_id}")
def get_device(device_id: str, platform: Platform = Depends(get_platform)) -> Dict[str, Any]:
    device = platform.devices.get(device_id)
    if device is None:
        raise HTTPException(status_code=404, detail="unknown device")
    payload = device.to_dict(platform.settings.offline_after_seconds)
    payload["latest"] = {
        metric: reading.to_dict() for metric, reading in platform.telemetry.latest(device_id).items()
    }
    payload["metrics"] = platform.telemetry.metrics(device_id)
    payload["open_alerts"] = [
        alert.to_dict() for alert in platform.alerts.list(state="firing", device_id=device_id)
    ]
    return payload


@router.patch("/{device_id}")
def patch_device(
    device_id: str, body: DevicePatch, platform: Platform = Depends(get_platform)
) -> Dict[str, Any]:
    device = platform.devices.get(device_id)
    if device is None:
        raise HTTPException(status_code=404, detail="unknown device")
    if body.name is not None:
        device.name = body.name
    if body.kind is not None:
        device.kind = body.kind
    if body.firmware is not None:
        device.firmware = body.firmware
    if body.twin_node is not None:
        twin = platform.twin
        if body.twin_node and twin is not None and twin.node(body.twin_node) is None:
            raise HTTPException(status_code=400, detail="unknown twin node")
        device.twin_node = body.twin_node
    if body.meta is not None:
        device.meta.update(body.meta)
    stored = platform.devices.upsert(device)
    return stored.to_dict(platform.settings.offline_after_seconds)


@router.delete("/{device_id}", status_code=204)
def delete_device(device_id: str, platform: Platform = Depends(get_platform)) -> None:
    if not platform.devices.delete(device_id):
        raise HTTPException(status_code=404, detail="unknown device")


@router.post("/{device_id}/command")
def send_command(
    device_id: str, body: CommandIn, platform: Platform = Depends(get_platform)
) -> Dict[str, Any]:
    if platform.devices.get(device_id) is None:
        raise HTTPException(status_code=404, detail="unknown device")
    delivered = platform.ingest.send_command(device_id, body.command)
    return {
        "device_id": device_id,
        "delivered": delivered,
        "detail": "" if delivered else "broker unavailable; command was not queued",
    }


@router.post("/directory/publish")
def publish_directory(platform: Platform = Depends(get_platform)) -> Dict[str, Any]:
    return {"published": platform.ingest.publish_directory()}
