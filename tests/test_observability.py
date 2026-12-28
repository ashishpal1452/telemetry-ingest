"""Tracing and structured logging."""

import json
import logging

from fastapi import FastAPI

from app.config import get_settings
from app.observability import JsonFormatter, configure_tracing


def test_tracing_disabled_without_endpoint():
    app = FastAPI()
    configure_tracing(app, get_settings())  # no OTEL endpoint in tests -> no-op
    assert not getattr(app, "_is_instrumented_by_opentelemetry", False)


def test_tracing_enabled_with_endpoint(monkeypatch):
    from opentelemetry.exporter.otlp.proto.http import trace_exporter
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    # Keep the test hermetic: spans go to memory, not to a collector.
    monkeypatch.setattr(trace_exporter, "OTLPSpanExporter", InMemorySpanExporter)
    settings = get_settings().__class__(**{**get_settings().__dict__, "otel_enabled": True})
    app = FastAPI()
    configure_tracing(app, settings)
    assert app._is_instrumented_by_opentelemetry


def test_json_log_lines():
    rec = logging.LogRecord("t", logging.INFO, __file__, 1, "hello %s", ("world",), None)
    out = json.loads(JsonFormatter().format(rec))
    assert out["msg"] == "hello world"
    assert out["level"] == "INFO"
