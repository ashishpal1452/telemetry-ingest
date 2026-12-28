"""Functional tests for the public API."""

from tests.conftest import HEADERS


def test_rejects_missing_key(client, frame):
    r = client.post("/telemetry", json=frame)
    assert r.status_code == 401


def test_ingest_and_read_back(client, frame):
    r = client.post("/telemetry", json=frame, headers=HEADERS)
    assert r.status_code == 201
    assert len(r.json()["checksum"]) == 64  # sha256 hex
    r = client.get("/telemetry/uav-001", headers=HEADERS)
    assert r.status_code == 200
    assert r.json()[0]["battery"] == 87.5


def test_read_respects_limit_and_order(client, frame):
    for ts in (1, 3, 2):
        client.post("/telemetry", json={**frame, "ts": ts}, headers=HEADERS)
    r = client.get("/telemetry/uav-001", params={"limit": 2}, headers=HEADERS)
    assert [row["ts"] for row in r.json()] == [3, 2]


def test_limit_out_of_range_is_rejected(client):
    assert client.get("/telemetry/uav-001", params={"limit": 0}, headers=HEADERS).status_code == 422
    assert (
        client.get("/telemetry/uav-001", params={"limit": 1000}, headers=HEADERS).status_code == 422
    )


def test_search_by_name(client, frame):
    client.post("/telemetry", json=frame, headers=HEADERS)
    r = client.get("/devices/search", params={"name": "alp"}, headers=HEADERS)
    assert r.status_code == 200
    assert len(r.json()) == 1


def test_health_ok(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_health_degraded_when_db_unreachable(client, monkeypatch):
    from app import db

    monkeypatch.setattr(db, "DB_PATH", "/nonexistent-dir/x.db")
    r = client.get("/health")
    assert r.status_code == 503


def test_metrics_exposed(client, frame):
    client.post("/telemetry", json=frame, headers=HEADERS)
    r = client.get("/metrics")
    assert r.status_code == 200
    body = r.text
    assert "http_requests_total" in body
    assert 'route="/telemetry"' in body
    assert "telemetry_frames_ingested_total" in body


def test_metrics_use_route_template_not_raw_path(client):
    client.get("/telemetry/some-random-device", headers=HEADERS)
    body = client.get("/metrics").text
    assert 'route="/telemetry/{device_id}"' in body
    assert "some-random-device" not in body
