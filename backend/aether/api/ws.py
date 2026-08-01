"""WebSocket fan-out for live telemetry and alerts.

Ingest runs on the MQTT network thread, while WebSockets live on the asyncio
loop.  :class:`LiveHub` is the bridge: the thread-side listener hands events to
the loop with ``call_soon_threadsafe`` and an async task drains the queue.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Dict, Optional, Set

from fastapi import WebSocket, WebSocketDisconnect

log = logging.getLogger("aether.api.ws")

MAX_QUEUE = 500


class LiveHub:
    """Broadcasts platform events to every connected dashboard."""

    def __init__(self) -> None:
        self._clients: Set[WebSocket] = set()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._queue: Optional[asyncio.Queue] = None
        self._pump: Optional[asyncio.Task] = None
        #: Event names a client may filter on; empty set means "everything".
        self.known_events = {"telemetry", "alert", "device_status", "decode_error"}

    # -- lifecycle ----------------------------------------------------------

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._queue = asyncio.Queue(maxsize=MAX_QUEUE)
        self._pump = asyncio.create_task(self._drain(), name="aether-ws-pump")

    async def stop(self) -> None:
        if self._pump is not None:
            self._pump.cancel()
            try:
                await self._pump
            except (asyncio.CancelledError, Exception):  # pragma: no cover - shutdown
                pass
            self._pump = None
        for client in list(self._clients):
            try:
                await client.close()
            except Exception:  # pragma: no cover - shutdown
                pass
        self._clients.clear()

    # -- thread-side entry point -------------------------------------------

    def publish_threadsafe(self, event: str, payload: Dict[str, Any]) -> None:
        """Called from the MQTT/ingest thread; never blocks the caller."""

        loop, queue_ = self._loop, self._queue
        if loop is None or queue_ is None or loop.is_closed():
            return

        def _put() -> None:
            try:
                queue_.put_nowait({"event": event, "data": payload})
            except asyncio.QueueFull:
                log.debug("live queue full, dropping %s event", event)

        try:
            loop.call_soon_threadsafe(_put)
        except RuntimeError:  # loop shut down between the check and the call
            pass

    async def _drain(self) -> None:
        assert self._queue is not None
        while True:
            message = await self._queue.get()
            await self.broadcast(message["event"], message["data"])

    # -- socket handling ----------------------------------------------------

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        self._clients.add(websocket)
        log.info("dashboard connected (%d live)", len(self._clients))

    def disconnect(self, websocket: WebSocket) -> None:
        self._clients.discard(websocket)

    async def broadcast(self, event: str, payload: Dict[str, Any]) -> None:
        if not self._clients:
            return
        message = json.dumps({"event": event, "data": payload}, default=str)
        dead = []
        for client in list(self._clients):
            try:
                await client.send_text(message)
            except (WebSocketDisconnect, RuntimeError):
                dead.append(client)
            except Exception:
                dead.append(client)
        for client in dead:
            self.disconnect(client)

    async def send_snapshot(self, websocket: WebSocket, payload: Dict[str, Any]) -> None:
        await websocket.send_text(json.dumps({"event": "snapshot", "data": payload}, default=str))

    @property
    def client_count(self) -> int:
        return len(self._clients)
