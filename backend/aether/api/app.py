"""FastAPI application factory.

Run it with::

    python -m aether.cli serve

or point uvicorn at :func:`create_app` directly::

    uvicorn aether.api.app:create_app --factory --reload
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import Any, Dict, Optional

from fastapi import Depends, FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .. import __version__
from ..config import Settings, get_settings
from ..rules.expressions import ExpressionError
from ..twin.scene import TwinValidationError
from . import routes_alerts, routes_devices, routes_rules, routes_telemetry, routes_twin
from .platform import Platform, get_platform, set_platform
from .ws import LiveHub

log = logging.getLogger("aether.api")

DESCRIPTION = """
Aether is an IoT digital-twin platform: MQTT ingest, a time-series store,
a debounced rules engine, and a live 3D dashboard.

* `POST /api/telemetry` -- HTTP uplink for devices without MQTT
* `GET  /api/twin/state` -- one-shot snapshot for a cold dashboard start
* `WS   /ws` -- live telemetry and alert stream
"""


def create_app(platform: Optional[Platform] = None, settings: Optional[Settings] = None) -> FastAPI:
    """Build the ASGI app.  Tests pass a pre-built platform; production does not."""

    resolved_settings = settings or (platform.settings if platform else get_settings())
    hub = LiveHub()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        active = platform or Platform(resolved_settings)
        set_platform(active)
        app.state.platform = active
        app.state.hub = hub

        await hub.start()
        active.ingest.add_listener(hub.publish_threadsafe)
        active.start()
        log.info("aether %s ready on %s", __version__, resolved_settings.database_path)
        try:
            yield
        finally:
            active.ingest.remove_listener(hub.publish_threadsafe)
            await hub.stop()
            if platform is None:  # only tear down what we created
                active.shutdown()
                set_platform(None)

    app = FastAPI(
        title="Aether IoT Digital Twin",
        description=DESCRIPTION,
        version=__version__,
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.cors_origin_list,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    if platform is not None:
        set_platform(platform)

    # -- error translation --------------------------------------------------

    @app.exception_handler(ExpressionError)
    async def _expression_error(request, exc: ExpressionError):
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    @app.exception_handler(TwinValidationError)
    async def _twin_error(request, exc: TwinValidationError):
        return JSONResponse(status_code=503, content={"detail": str(exc)})

    # -- routes -------------------------------------------------------------

    @app.get("/api/health", tags=["system"])
    def health(active: Platform = Depends(get_platform)) -> Dict[str, Any]:
        payload = active.health()
        payload["version"] = __version__
        payload["live_clients"] = hub.client_count
        return payload

    app.include_router(routes_devices.router)
    app.include_router(routes_telemetry.router)
    app.include_router(routes_rules.router)
    app.include_router(routes_alerts.router)
    app.include_router(routes_twin.router)

    @app.websocket("/ws")
    async def live(websocket: WebSocket) -> None:
        active = get_platform()
        await hub.connect(websocket)
        try:
            offline_after = active.settings.offline_after_seconds
            await hub.send_snapshot(
                websocket,
                {
                    "devices": [d.to_dict(offline_after) for d in active.devices.list()],
                    "alerts": [a.to_dict() for a in active.alerts.list(state="firing", limit=200)],
                },
            )
            while True:
                # The dashboard only sends keepalives; reading also detects close.
                await websocket.receive_text()
        except WebSocketDisconnect:
            pass
        except Exception:
            log.debug("websocket closed unexpectedly", exc_info=True)
        finally:
            hub.disconnect(websocket)

    # Mounted last so every /api path wins over the static dashboard.
    web_root = resolved_settings.web_root
    if web_root.is_dir():
        app.mount("/", StaticFiles(directory=str(web_root), html=True), name="dashboard")
    else:
        log.warning("web root %s does not exist; dashboard not served", web_root)

    return app


app = None  # populated by `uvicorn aether.api.app:create_app --factory`
