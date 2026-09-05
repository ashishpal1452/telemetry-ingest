# telemetry-ingest

Small FastAPI service that receives telemetry frames from field devices and stores them in SQLite.

## Endpoints

| Method | Path | Description |
|--------|------|-------------|
| POST | `/telemetry` | Ingest one frame (header `X-API-Key`) |
| GET | `/telemetry/{device_id}?limit=10` | Latest frames for a device |
| GET | `/devices/search?name=...` | Search frames by device name (ops dashboard) |

## Run locally

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
pytest -q
uvicorn app.main:app --reload
```

## Run with Docker

```bash
docker compose up --build
curl -X POST localhost:8000/telemetry \
  -H "X-API-Key: <key>" -H "Content-Type: application/json" \
  -d '{"device_id":"uav-001","ts":1700000000,"battery":87.5,"lat":17.38,"lon":78.48,"altitude":120}'
```

## Notes

- Configuration is via environment variables (`API_KEY`, `DB_PATH`).
- No CI is set up yet. That is your job.
