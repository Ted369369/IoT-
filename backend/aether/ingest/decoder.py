"""Topic parsing and payload decoding for uplink frames.

Field devices are rarely consistent, so the decoder accepts three shapes:

1. ``{"ts": 1712345678000, "metrics": {"temp": 22.4, "rh": 51}}`` -- canonical.
2. ``{"temp": 22.4, "rh": 51, "rssi": -67}`` -- flat, timestamped on arrival.
3. ``22.4`` or ``temp=22.4,rh=51`` -- bare values from tiny sketches.

Anything non-numeric is preserved under ``Frame.meta`` rather than dropped, so
firmware version strings and IP addresses still reach the device record.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

from ..models import Frame, now_ms


class DecodeError(ValueError):
    """Raised when a payload cannot be turned into a usable frame."""


@dataclass
class TopicParts:
    root: str
    device_id: str
    channel: str  # "telemetry" | "status" | "ack" | ...
    rest: Tuple[str, ...] = ()


def parse_topic(topic: str, root: str = "aether") -> Optional[TopicParts]:
    """Split ``<root>/dev/<device_id>/<channel>[/...]``.

    Returns ``None`` for topics outside the device namespace so callers can
    ignore system topics without raising.
    """

    parts = [p for p in str(topic).split("/") if p != ""]
    if len(parts) < 4:
        return None
    if parts[0] != root or parts[1] != "dev":
        return None
    return TopicParts(root=parts[0], device_id=parts[2], channel=parts[3], rest=tuple(parts[4:]))


def _coerce_number(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        number = float(value)
        return None if math.isnan(number) or math.isinf(number) else number
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            number = float(text)
        except ValueError:
            return None
        return None if math.isnan(number) or math.isinf(number) else number
    return None


def _normalise_ts(raw: Any) -> Optional[int]:
    number = _coerce_number(raw)
    if number is None or number <= 0:
        return None
    # Accept seconds, milliseconds or microseconds and normalise to ms.
    if number < 1e11:
        return int(number * 1000)
    if number < 1e14:
        return int(number)
    return int(number / 1000)


def _parse_kv_string(text: str) -> Dict[str, Any]:
    fields: Dict[str, Any] = {}
    for chunk in text.replace(";", ",").split(","):
        key, sep, value = chunk.partition("=")
        if not sep:
            continue
        key = key.strip()
        if key:
            fields[key] = value.strip()
    return fields


def decode_payload(
    payload: Any, device_id: str, default_metric: str = "value", received_ms: Optional[int] = None
) -> Frame:
    """Turn a raw MQTT payload into a :class:`~aether.models.Frame`."""

    if isinstance(payload, (bytes, bytearray)):
        try:
            payload = payload.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise DecodeError("payload is not valid UTF-8") from exc

    arrival = received_ms or now_ms()
    body: Any = payload

    if isinstance(payload, str):
        text = payload.strip()
        if not text:
            raise DecodeError("payload is empty")
        try:
            body = json.loads(text)
        except ValueError:
            number = _coerce_number(text)
            if number is not None:
                body = {default_metric: number}
            elif "=" in text:
                body = _parse_kv_string(text)
            else:
                raise DecodeError("payload is neither JSON, a number, nor key=value") from None

    if isinstance(body, (int, float)):
        body = {default_metric: body}

    if not isinstance(body, dict):
        raise DecodeError("payload must decode to an object")

    ts = _normalise_ts(body.get("ts") or body.get("timestamp") or body.get("time")) or arrival
    quality_raw = _coerce_number(body.get("q", body.get("quality", 100)))
    quality = int(quality_raw) if quality_raw is not None else 100
    quality = max(0, min(100, quality))

    metrics: Dict[str, float] = {}
    meta: Dict[str, Any] = {}

    source = body.get("metrics") if isinstance(body.get("metrics"), dict) else body
    for key, value in source.items():
        if key in ("ts", "timestamp", "time", "q", "quality", "metrics"):
            continue
        number = _coerce_number(value)
        if number is None:
            meta[key] = value
        else:
            metrics[str(key)] = number

    # When "metrics" was present, everything outside it is metadata.
    if source is not body:
        for key, value in body.items():
            if key in ("metrics", "ts", "timestamp", "time", "q", "quality"):
                continue
            number = _coerce_number(value)
            meta[key] = value if number is None else number

    if not metrics and not meta:
        raise DecodeError("payload contained no fields")

    return Frame(device_id=device_id, ts=ts, metrics=metrics, quality=quality, meta=meta)


def decode_status(payload: Any) -> Dict[str, Any]:
    """Decode a retained ``.../status`` payload into a metadata dict."""

    if isinstance(payload, (bytes, bytearray)):
        payload = payload.decode("utf-8", errors="replace")
    if isinstance(payload, str):
        text = payload.strip()
        if not text:
            return {"online": False}
        if text.lower() in ("online", "1", "true"):
            return {"online": True}
        if text.lower() in ("offline", "0", "false"):
            return {"online": False}
        try:
            payload = json.loads(text)
        except ValueError:
            return {"status": text}
    if isinstance(payload, dict):
        return dict(payload)
    return {"status": payload}
