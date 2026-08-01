"""Request/response bodies for the REST API."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class DeviceIn(BaseModel):
    device_id: str = Field(..., min_length=1, max_length=64)
    name: str = ""
    kind: str = "sensor"
    firmware: str = ""
    twin_node: str = ""
    meta: Dict[str, Any] = Field(default_factory=dict)


class DevicePatch(BaseModel):
    name: Optional[str] = None
    kind: Optional[str] = None
    firmware: Optional[str] = None
    twin_node: Optional[str] = None
    meta: Optional[Dict[str, Any]] = None


class FrameIn(BaseModel):
    """HTTP uplink -- the same shape the MQTT decoder produces."""

    device_id: str = Field(..., min_length=1, max_length=64)
    ts: Optional[int] = None
    metrics: Dict[str, float] = Field(default_factory=dict)
    quality: int = 100
    meta: Dict[str, Any] = Field(default_factory=dict)


class CommandIn(BaseModel):
    command: Dict[str, Any] = Field(default_factory=dict)


class RuleIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    expression: str = Field(..., min_length=1)
    target: str = "*"
    severity: str = "warning"
    enabled: bool = True
    for_seconds: int = 0
    cooldown_seconds: int = 300
    message: str = ""
    actions: List[Dict[str, Any]] = Field(default_factory=list)


class RulePatch(BaseModel):
    name: Optional[str] = None
    expression: Optional[str] = None
    target: Optional[str] = None
    severity: Optional[str] = None
    enabled: Optional[bool] = None
    for_seconds: Optional[int] = None
    cooldown_seconds: Optional[int] = None
    message: Optional[str] = None
    actions: Optional[List[Dict[str, Any]]] = None


class PreviewIn(BaseModel):
    expression: str = Field(..., min_length=1)
    device_id: str = Field(..., min_length=1)
