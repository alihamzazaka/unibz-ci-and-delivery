"""Distributed tracing with OpenTelemetry, exported to Jaeger.

Every request to this service, every direct call to the other service and every loan event
becomes a span. The trace context travels with the work: in the W3C `traceparent` header of
HTTP requests, and in the headers of RabbitMQ messages. So one user action is one trace in
Jaeger, through the gateway, both services and the message broker.

Spans are sent with OTLP/HTTP to OTEL_EXPORTER_OTLP_ENDPOINT (Jaeger in Docker Compose:
http://jaeger:4318). Without that variable (unit tests, local runs) nothing is exported;
tests attach an in-memory exporter to `provider` to check the spans.
"""
import os

from fastapi import FastAPI
from opentelemetry import propagate, trace
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

SERVICE = "equipment-service"

# this service's own provider (not the global one), so that two services in one test process
# still report under their own names
provider = TracerProvider(resource=Resource.create({"service.name": SERVICE}))
if os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT"):
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
tracer = provider.get_tracer(SERVICE)


def instrument(app: FastAPI) -> None:
    """A SERVER span for every request; an incoming traceparent continues the caller's trace.
    /health (Docker's healthcheck every few seconds) is left out."""
    FastAPIInstrumentor.instrument_app(app, tracer_provider=provider, excluded_urls="health",
                                       exclude_spans=["receive", "send"])


def inject(carrier: dict) -> dict:
    """Write the current trace context into headers (traceparent) and return them."""
    propagate.inject(carrier)
    return carrier


def extract(carrier: dict | None):
    """The trace context found in headers, to continue that trace."""
    return propagate.extract(carrier or {})


def current_trace_id() -> str:
    ctx = trace.get_current_span().get_span_context()
    return format(ctx.trace_id, "032x") if ctx.is_valid else ""


def flush() -> None:
    provider.force_flush(timeout_millis=3000)
