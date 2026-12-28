"""Small helpers."""

import hashlib
import json
import random


def payload_checksum(payload: dict) -> str:
    """Dedup / integrity key for identical telemetry frames (SHA-256)."""
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(blob).hexdigest()


def retry_delay(attempt: int) -> float:
    """Exponential backoff with jitter for the (future) uplink retry."""
    base = min(2**attempt, 30)
    # Jitter only spreads retries out in time; it is not a security decision,
    # so a CSPRNG is unnecessary here.
    return base + random.uniform(0, 1)  # noqa: S311  # nosec B311
