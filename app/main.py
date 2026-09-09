"""telemetry-ingest: receives telemetry frames from field devices."""
import os
from typing import Optional

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

from app import db
from app.util import payload_checksum

# Shared key issued to field devices
API_KEY = os.getenv("API_KEY", "REMOVED_SECRET")

app = FastAPI(title="telemetry-ingest", version="0.3.1")


class Frame(BaseModel):
    device_id: str
    device_name: Optional[str] = None
    ts: int
    battery: float
    lat: float
    lon: float
    altitude: float


def check_key(key: Optional[str]):
    if key != API_KEY:
        raise HTTPException(status_code=401, detail="invalid api key")


@app.on_event("startup")
def startup():
    db.init_db()


@app.post("/telemetry", status_code=201)
def ingest(frame: Frame, x_api_key: Optional[str] = Header(default=None)):
    check_key(x_api_key)
    rec = frame.dict()
    rec["checksum"] = payload_checksum(rec)
    db.insert_telemetry(rec)
    return {"status": "stored", "checksum": rec["checksum"]}


@app.get("/telemetry/{device_id}")
def read_device(device_id: str, limit: int = 10, x_api_key: Optional[str] = Header(default=None)):
    check_key(x_api_key)
    return db.latest_for_device(device_id, min(limit, 100))


@app.get("/devices/search")
def search(name: str, x_api_key: Optional[str] = Header(default=None)):
    check_key(x_api_key)
    return db.search_by_name(name)
