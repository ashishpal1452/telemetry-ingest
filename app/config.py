"""Runtime configuration.

Secrets are never baked into the code or the image. The API key is read, in
order of preference, from:

1. the file named by ``API_KEY_FILE`` (Docker / Kubernetes secret mount), or
2. the ``API_KEY`` environment variable (local development, CI).

There is deliberately no default: the service refuses to start without a key.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

MIN_API_KEY_LENGTH = 24
VALID_ENVS = {"development", "test", "staging", "production"}


class ConfigError(RuntimeError):
    """Raised when the service is started with missing or unsafe configuration."""


@dataclass(frozen=True)
class Settings:
    app_env: str
    db_path: str
    api_keys: tuple[str, ...]
    log_level: str
    max_body_bytes: int
    otel_enabled: bool
    service_name: str
    service_version: str

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"


def _read_api_keys() -> tuple[str, ...]:
    key_file = os.getenv("API_KEY_FILE")
    if key_file:
        path = Path(key_file)
        if not path.is_file():
            raise ConfigError(f"API_KEY_FILE points to a missing file: {key_file}")
        raw = path.read_text(encoding="utf-8")
    else:
        raw = os.getenv("API_KEY", "")

    # One key per line or comma separated: lets a new key be rolled out next to
    # the old one, so a rotation needs no downtime.
    keys = tuple(k.strip() for k in raw.replace(",", "\n").splitlines() if k.strip())
    if not keys:
        raise ConfigError("No API key configured: set API_KEY_FILE (preferred) or API_KEY")
    for key in keys:
        if len(key) < MIN_API_KEY_LENGTH:
            raise ConfigError(f"API key is too short: at least {MIN_API_KEY_LENGTH} chars needed")
    return keys


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    app_env = os.getenv("APP_ENV", "development").lower()
    if app_env not in VALID_ENVS:
        raise ConfigError(f"APP_ENV must be one of {sorted(VALID_ENVS)}, got {app_env!r}")

    return Settings(
        app_env=app_env,
        db_path=os.getenv("DB_PATH", "telemetry.db"),
        api_keys=_read_api_keys(),
        log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
        max_body_bytes=int(os.getenv("MAX_BODY_BYTES", "65536")),
        otel_enabled=bool(os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT")),
        service_name=os.getenv("OTEL_SERVICE_NAME", "telemetry-ingest"),
        service_version=os.getenv("SERVICE_VERSION", "0.4.0"),
    )
