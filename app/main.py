"""telemetry-ingest: receives telemetry frames from field devices."""

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, Path, Query, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, ConfigDict, Field

from app import db
from app.config import get_settings
from app.observability import (
    APP_INFO,
    FRAMES_INGESTED,
    MetricsMiddleware,
    configure_logging,
    configure_tracing,
)
from app.security import (
    BodySizeLimitMiddleware,
    RateLimitMiddleware,
    SecurityHeadersMiddleware,
    require_api_key,
)
from app.util import payload_checksum

settings = get_settings()  # fail fast at import if config is missing or unsafe
configure_logging(settings)
log = logging.getLogger("telemetry_ingest")

DEVICE_ID_PATTERN = r"^[A-Za-z0-9_.:-]{1,64}$"


class Frame(BaseModel):
    """One telemetry frame. Unknown fields are rejected, every value is bounded."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    device_id: str = Field(pattern=DEVICE_ID_PATTERN)
    device_name: str | None = Field(default=None, max_length=128)
    ts: int = Field(ge=0, le=4_102_444_800, description="Unix epoch seconds")
    battery: float = Field(ge=0, le=100, allow_inf_nan=False)
    lat: float = Field(ge=-90, le=90, allow_inf_nan=False)
    lon: float = Field(ge=-180, le=180, allow_inf_nan=False)
    altitude: float = Field(ge=-1_000, le=100_000, allow_inf_nan=False)


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init_db()
    APP_INFO.labels(settings.service_version, settings.app_env).set(1)
    log.info("telemetry-ingest started env=%s", settings.app_env)
    yield


app = FastAPI(
    title="telemetry-ingest",
    version=settings.service_version,
    lifespan=lifespan,
    # Interactive docs are an information leak in production.
    docs_url=None if settings.is_production else "/docs",
    redoc_url=None,
    openapi_url=None if settings.is_production else "/openapi.json",
)

# Middleware runs outermost-last-added: metrics see every response, including
# 413/429 rejections from the hardening layers.
app.add_middleware(RateLimitMiddleware, per_minute=int(os.getenv("RATE_LIMIT_PER_MINUTE", "600")))
app.add_middleware(BodySizeLimitMiddleware, max_bytes=settings.max_body_bytes)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(MetricsMiddleware)
configure_tracing(app, settings)

Authenticated = Annotated[None, Depends(require_api_key)]


@app.exception_handler(RequestValidationError)
async def validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
    # Report where and why validation failed, but never echo the submitted
    # value back (reflected input, and NaN/Infinity are not valid JSON anyway).
    errors = [
        {"loc": e.get("loc"), "msg": e.get("msg"), "type": e.get("type")} for e in exc.errors()
    ]
    return JSONResponse(status_code=422, content={"detail": errors})


@app.exception_handler(Exception)
async def unhandled_error(_, exc: Exception) -> JSONResponse:
    # Log the detail server side, never leak stack traces or SQL to clients.
    log.exception("unhandled error: %s", type(exc).__name__)
    return JSONResponse(status_code=500, content={"detail": "internal server error"})


@app.get("/health", tags=["ops"])
def health(response: Response) -> dict:
    """Liveness + readiness: the process is up and the database answers."""
    if db.ping():
        return {"status": "ok"}
    response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {"status": "degraded", "db": "unreachable"}


@app.get("/metrics", tags=["ops"], include_in_schema=False)
def metrics() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.post("/telemetry", status_code=status.HTTP_201_CREATED, tags=["telemetry"])
def ingest(frame: Frame, _: Authenticated) -> dict:
    rec = frame.model_dump()
    rec["checksum"] = payload_checksum(rec)
    db.insert_telemetry(rec)
    FRAMES_INGESTED.inc()
    return {"status": "stored", "checksum": rec["checksum"]}


@app.get("/telemetry/{device_id}", tags=["telemetry"])
def read_device(
    _: Authenticated,
    device_id: Annotated[str, Path(pattern=DEVICE_ID_PATTERN)],
    limit: Annotated[int, Query(ge=1, le=100)] = 10,
) -> list[dict]:
    return db.latest_for_device(device_id, limit)


@app.get("/devices/search", tags=["telemetry"])
def search(
    _: Authenticated,
    name: Annotated[str, Query(min_length=1, max_length=64)],
) -> list[dict]:
    return db.search_by_name(name)
