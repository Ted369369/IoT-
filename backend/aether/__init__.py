"""Aether -- an IoT digital-twin platform.

The package is split into four independent layers:

* ``aether.storage``  -- SQLite-backed device/telemetry/alert persistence.
* ``aether.ingest``   -- MQTT subscriber that decodes and stores uplink frames.
* ``aether.rules``    -- expression evaluator and alert state machine.
* ``aether.api``      -- FastAPI REST surface plus a WebSocket live feed.

Every layer can be imported on its own; optional third-party dependencies
(``paho-mqtt``, ``fastapi``) are only required by the layer that uses them.
"""

__version__ = "0.1.0"
__all__ = ["__version__"]
