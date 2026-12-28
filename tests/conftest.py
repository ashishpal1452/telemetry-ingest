"""Shared fixtures. Env vars are set before the app is imported."""

import os
import tempfile

TEST_API_KEY = "test-key-not-a-real-secret-0001"  # gitleaks:allow (fixture)
os.environ.setdefault("API_KEY", TEST_API_KEY)
os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("RATE_LIMIT_PER_MINUTE", "0")  # rate limiter tested in isolation
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "test.db")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import db  # noqa: E402
from app.main import app  # noqa: E402

HEADERS = {"X-API-Key": TEST_API_KEY}


@pytest.fixture
def frame() -> dict:
    return {
        "device_id": "uav-001",
        "device_name": "alpha",
        "ts": 1700000000,
        "battery": 87.5,
        "lat": 17.385,
        "lon": 78.4867,
        "altitude": 120.0,
    }


@pytest.fixture
def client(tmp_path, monkeypatch):
    """A client with its own empty database per test."""
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "t.db"))
    with TestClient(app) as c:
        yield c
