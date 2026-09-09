import os
import tempfile

os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "test.db")
os.environ["API_KEY"] = "test-key"

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

HEADERS = {"X-API-Key": "test-key"}
FRAME = {
    "device_id": "uav-001",
    "device_name": "alpha",
    "ts": 1700000000,
    "battery": 87.5,
    "lat": 17.385,
    "lon": 78.4867,
    "altitude": 120.0,
}


def test_rejects_missing_key():
    with TestClient(app) as client:
        r = client.post("/telemetry", json=FRAME)
        assert r.status_code == 401


def test_ingest_and_read_back():
    with TestClient(app) as client:
        r = client.post("/telemetry", json=FRAME, headers=HEADERS)
        assert r.status_code == 201
        assert "checksum" in r.json()
        r = client.get("/telemetry/uav-001", headers=HEADERS)
        assert r.status_code == 200
        assert r.json()[0]["battery"] == 87.5


def test_search_by_name():
    with TestClient(app) as client:
        client.post("/telemetry", json=FRAME, headers=HEADERS)
        r = client.get("/devices/search", params={"name": "alp"}, headers=HEADERS)
        assert r.status_code == 200
        assert len(r.json()) >= 1
