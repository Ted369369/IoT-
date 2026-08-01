"""Runtime configuration.

Settings come from environment variables, optionally seeded from a ``.env``
file next to the repository root.  The loader is deliberately dependency-free
so the platform boots on a bare Python install.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Optional

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ENV_FILE = REPO_ROOT / ".env"


def load_env_file(path: Optional[Path] = None, override: bool = False) -> Dict[str, str]:
    """Read a ``KEY=value`` file into ``os.environ``.

    Blank lines, ``#`` comments and an optional ``export`` prefix are ignored.
    Values may be wrapped in single or double quotes.  Returns the mapping that
    was parsed, whether or not it was applied.
    """

    env_path = Path(path) if path is not None else DEFAULT_ENV_FILE
    parsed: Dict[str, str] = {}
    if not env_path.is_file():
        return parsed

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        key, sep, value = line.partition("=")
        if not sep:
            continue
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if not key:
            continue
        parsed[key] = value
        if override or key not in os.environ:
            os.environ[key] = value
    return parsed


def _get(name: str, default: str) -> str:
    value = os.environ.get(name)
    return default if value is None or value == "" else value


def _get_int(name: str, default: int) -> int:
    try:
        return int(_get(name, str(default)))
    except ValueError:
        return default


def _get_float(name: str, default: float) -> float:
    try:
        return float(_get(name, str(default)))
    except ValueError:
        return default


def _get_bool(name: str, default: bool) -> bool:
    return _get(name, "1" if default else "0").strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class MqttSettings:
    host: str = "localhost"
    port: int = 1883
    username: Optional[str] = None
    password: Optional[str] = None
    tls: bool = False
    client_id: str = "aether-ingest"
    keepalive: int = 45
    topic_root: str = "aether"
    qos: int = 1

    @property
    def uplink_filter(self) -> str:
        return f"{self.topic_root}/dev/+/#"

    def topic(self, *parts: str) -> str:
        return "/".join((self.topic_root,) + parts)


@dataclass
class Settings:
    """Everything the platform needs to run, resolved once at startup."""

    database_path: Path = REPO_ROOT / "data" / "aether.db"
    twin_model_path: Path = REPO_ROOT / "web" / "data" / "twin_model.json"
    web_root: Path = REPO_ROOT / "web"

    api_host: str = "127.0.0.1"
    api_port: int = 8000
    api_cors_origins: str = "*"

    # A device is considered offline once no frame arrives for this long.
    offline_after_seconds: int = 90
    # Telemetry older than this is pruned by the retention sweep.
    retention_days: int = 30
    retention_sweep_seconds: int = 3600

    rule_eval_min_interval: float = 0.5
    # Frame-driven evaluation can never fire a liveness rule -- a silent device
    # sends nothing to trigger it -- so a sweep re-evaluates every device.
    rule_sweep_seconds: float = 30.0
    webhook_timeout: float = 5.0

    mqtt: MqttSettings = field(default_factory=MqttSettings)

    @classmethod
    def from_env(cls, env_file: Optional[Path] = None) -> Settings:
        load_env_file(env_file)
        mqtt = MqttSettings(
            host=_get("AETHER_MQTT_HOST", "localhost"),
            port=_get_int("AETHER_MQTT_PORT", 1883),
            username=os.environ.get("AETHER_MQTT_USERNAME") or None,
            password=os.environ.get("AETHER_MQTT_PASSWORD") or None,
            tls=_get_bool("AETHER_MQTT_TLS", False),
            client_id=_get("AETHER_MQTT_CLIENT_ID", "aether-ingest"),
            keepalive=_get_int("AETHER_MQTT_KEEPALIVE", 45),
            topic_root=_get("AETHER_MQTT_TOPIC_ROOT", "aether").rstrip("/"),
            qos=_get_int("AETHER_MQTT_QOS", 1),
        )
        return cls(
            database_path=Path(_get("AETHER_DB_PATH", str(REPO_ROOT / "data" / "aether.db"))),
            twin_model_path=Path(
                _get("AETHER_TWIN_MODEL", str(REPO_ROOT / "web" / "data" / "twin_model.json"))
            ),
            web_root=Path(_get("AETHER_WEB_ROOT", str(REPO_ROOT / "web"))),
            api_host=_get("AETHER_API_HOST", "127.0.0.1"),
            api_port=_get_int("AETHER_API_PORT", 8000),
            api_cors_origins=_get("AETHER_API_CORS_ORIGINS", "*"),
            offline_after_seconds=_get_int("AETHER_OFFLINE_AFTER_SECONDS", 90),
            retention_days=_get_int("AETHER_RETENTION_DAYS", 30),
            retention_sweep_seconds=_get_int("AETHER_RETENTION_SWEEP_SECONDS", 3600),
            rule_eval_min_interval=_get_float("AETHER_RULE_MIN_INTERVAL", 0.5),
            rule_sweep_seconds=_get_float("AETHER_RULE_SWEEP_SECONDS", 30.0),
            webhook_timeout=_get_float("AETHER_WEBHOOK_TIMEOUT", 5.0),
            mqtt=mqtt,
        )

    @property
    def cors_origin_list(self):
        raw = self.api_cors_origins.strip()
        if raw == "*":
            return ["*"]
        return [origin.strip() for origin in raw.split(",") if origin.strip()]


_settings: Optional[Settings] = None


def get_settings(reload: bool = False) -> Settings:
    """Return the process-wide settings singleton."""

    global _settings
    if _settings is None or reload:
        _settings = Settings.from_env()
    return _settings
