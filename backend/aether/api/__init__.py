"""HTTP + WebSocket surface.

Importing this package pulls in FastAPI, which is an optional dependency of the
platform as a whole -- the storage, rules and ingest layers do not need it.
"""

from .platform import Platform, get_platform, set_platform

__all__ = ["Platform", "get_platform", "set_platform"]
