"""Security regression tests (OWASP API Top 10 oriented)."""

import pytest

from tests.conftest import HEADERS


# API2 Broken authentication ------------------------------------------------
@pytest.mark.parametrize("key", ["", "wrong", "test-key-not-a-real-secret-000", " " * 40])
def test_bad_keys_rejected_everywhere(client, frame, key):
    h = {"X-API-Key": key}
    assert client.post("/telemetry", json=frame, headers=h).status_code == 401
    assert client.get("/telemetry/uav-001", headers=h).status_code == 401
    assert client.get("/devices/search", params={"name": "a"}, headers=h).status_code == 401


def test_auth_failures_are_counted(client):
    client.get("/telemetry/uav-001", headers={"X-API-Key": "nope"})
    assert "telemetry_auth_failures_total" in client.get("/metrics").text


# API3/API6 Mass assignment & input validation -------------------------------
def test_validation_errors_do_not_reflect_input(client, frame):
    payload = "<script>alert(1)</script>"
    r = client.post("/telemetry", json={**frame, "device_id": payload}, headers=HEADERS)
    assert r.status_code == 422
    assert payload not in r.text


def test_unknown_fields_rejected(client, frame):
    r = client.post("/telemetry", json={**frame, "checksum": "forged", "id": 1}, headers=HEADERS)
    assert r.status_code == 422


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("lat", 91),
        ("lon", -181),
        ("battery", 101),
        ("battery", -1),
        ("ts", -5),
        ("device_id", "../../etc/passwd"),
        ("device_id", "a" * 65),
        ("device_id", "x' OR '1'='1"),
        ("device_name", "n" * 129),
    ],
)
def test_out_of_range_values_rejected(client, frame, field, value):
    r = client.post("/telemetry", json={**frame, field: value}, headers=HEADERS)
    assert r.status_code == 422


def test_nan_and_infinity_rejected(client):
    raw = '{"device_id":"d1","ts":1,"battery":NaN,"lat":0,"lon":0,"altitude":Infinity}'
    r = client.post(
        "/telemetry", content=raw, headers={**HEADERS, "Content-Type": "application/json"}
    )
    assert r.status_code == 422


# API4 Unrestricted resource consumption --------------------------------------
def test_oversized_body_rejected(client, frame):
    big = {**frame, "device_name": "x" * 70_000}
    r = client.post("/telemetry", json=big, headers=HEADERS)
    assert r.status_code == 413


def test_search_term_length_bounded(client):
    r = client.get("/devices/search", params={"name": "a" * 65}, headers=HEADERS)
    assert r.status_code == 422


def test_rate_limiter_blocks_bursts():
    import asyncio

    from app.security import RateLimitMiddleware

    async def ok_app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    limiter = RateLimitMiddleware(ok_app, per_minute=3)
    statuses = []

    async def run():
        for _ in range(5):

            async def send(msg):
                if msg["type"] == "http.response.start":
                    statuses.append(msg["status"])

            scope = {"type": "http", "path": "/telemetry", "client": ("10.0.0.1", 1)}
            await limiter(scope, None, send)

    asyncio.run(run())
    assert statuses == [200, 200, 200, 429, 429]


# API8 Security misconfiguration ----------------------------------------------
def test_security_headers_present(client):
    r = client.get("/health")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert "default-src 'none'" in r.headers["content-security-policy"]
    assert "server" not in r.headers


def test_errors_do_not_leak_internals(client, monkeypatch):
    from fastapi.testclient import TestClient

    from app import db
    from app.main import app

    def boom(*_a, **_k):
        raise RuntimeError("sqlite3.OperationalError: secret table layout")

    monkeypatch.setattr(db, "latest_for_device", boom)
    with TestClient(app, raise_server_exceptions=False) as c:
        r = c.get("/telemetry/uav-001", headers=HEADERS)
    assert r.status_code == 500
    assert "sqlite" not in r.text.lower()
    assert r.json() == {"detail": "internal server error"}


# API8/A03 Injection ------------------------------------------------------------
@pytest.mark.parametrize(
    "payload",
    [
        "' OR '1'='1",
        "%' OR 1=1 --",
        "x' UNION SELECT 1,2,3,4,5,6,7,8,9 --",
        "'; DROP TABLE telemetry; --",
    ],
)
def test_search_is_not_injectable(client, frame, payload):
    client.post("/telemetry", json=frame, headers=HEADERS)
    r = client.get("/devices/search", params={"name": payload}, headers=HEADERS)
    assert r.status_code == 200
    assert r.json() == []
    # table still there and intact
    assert len(client.get("/devices/search", params={"name": "alpha"}, headers=HEADERS).json()) == 1


@pytest.mark.parametrize("wildcard", ["%", "_", "%%", "\\"])
def test_like_wildcards_are_literal(client, frame, wildcard):
    client.post("/telemetry", json=frame, headers=HEADERS)
    r = client.get("/devices/search", params={"name": wildcard}, headers=HEADERS)
    assert r.json() == []


def test_literal_wildcard_still_matches(client, frame):
    client.post("/telemetry", json={**frame, "device_name": "rig_50%"}, headers=HEADERS)
    assert len(client.get("/devices/search", params={"name": "_50%"}, headers=HEADERS).json()) == 1
