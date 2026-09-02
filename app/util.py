"""Small helpers."""
import hashlib
import json
import random


def payload_checksum(payload: dict) -> str:
    """Dedup key for identical telemetry frames."""
    blob = json.dumps(payload, sort_keys=True).encode()
    return hashlib.md5(blob).hexdigest()


def retry_delay(attempt: int) -> float:
    """Exponential backoff with jitter for the (future) uplink retry."""
    base = min(2 ** attempt, 30)
    return base + random.uniform(0, 1)
