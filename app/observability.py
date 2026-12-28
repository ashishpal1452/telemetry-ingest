"""Metrics (Prometheus), tracing (OpenTelemetry) and structured logging."""

from __future__ import annotations

import json
import logging
import time

from prometheus_client import Counter, Gauge, Histogram
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.config import Settings

# ---------------------------------------------------------------- metrics --
HTTP_REQUESTS = Counter(
    "http_requests_total",
    "HTTP requests by method, route template and status code.",
    ["method", "route", "status"],
)
HTTP_LATENCY = Histogram(
    "http_request_duration_seconds",
    "HTTP request latency by method and route template.",
    ["method", "route"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)
HTTP_IN_FLIGHT = Gauge("http_requests_in_flight", "Requests currently being served.")
FRAMES_INGESTED = Counter("telemetry_frames_ingested_total", "Telemetry frames stored.")
AUTH_FAILURES = Counter("telemetry_auth_failures_total", "Requests rejected for a bad API key.")
APP_INFO = Gauge("telemetry_ingest_info", "Build info.", ["version", "env"])


class MetricsMiddleware:
    """Pure ASGI middleware: records RED metrics per *route template*.

    The route template (``/telemetry/{device_id}``) is used instead of the raw
    path, so an attacker cannot blow up label cardinality with random URLs.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        status_code = 500
        start = time.perf_counter()

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
            await send(message)

        HTTP_IN_FLIGHT.inc()
        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            HTTP_IN_FLIGHT.dec()
            route = scope.get("route")
            template = getattr(route, "path", None) or "unmatched"
            method = scope.get("method", "GET")
            HTTP_LATENCY.labels(method, template).observe(time.perf_counter() - start)
            HTTP_REQUESTS.labels(method, template, str(status_code)).inc()


# ---------------------------------------------------------------- logging --
class JsonFormatter(logging.Formatter):
    """One JSON object per line, with trace/span ids when a span is active."""

    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        try:
            from opentelemetry import trace

            ctx = trace.get_current_span().get_span_context()
            if ctx.is_valid:
                entry["trace_id"] = format(ctx.trace_id, "032x")
                entry["span_id"] = format(ctx.span_id, "016x")
        except ImportError:  # pragma: no cover - tracing is optional
            pass
        if record.exc_info:
            entry["exc"] = self.formatException(record.exc_info)
        return json.dumps(entry)


def configure_logging(settings: Settings) -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(settings.log_level)


# ---------------------------------------------------------------- tracing --
def configure_tracing(app, settings: Settings) -> None:
    """Enable OpenTelemetry tracing when OTEL_EXPORTER_OTLP_ENDPOINT is set.

    Endpoint, headers and sampling all come from the standard OTEL_* env vars,
    so nothing is hard-coded. Without an endpoint the SDK is not loaded at all.
    """
    if not settings.otel_enabled:
        return

    from opentelemetry import trace
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    resource = Resource.create(
        {
            "service.name": settings.service_name,
            "service.version": settings.service_version,
            "deployment.environment.name": settings.app_env,
        }
    )
    provider = TracerProvider(resource=resource)
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)
    # Health and metrics scrapes would only add noise to traces.
    FastAPIInstrumentor.instrument_app(app, excluded_urls="health,metrics")
    logging.getLogger(__name__).info("OpenTelemetry tracing enabled")
