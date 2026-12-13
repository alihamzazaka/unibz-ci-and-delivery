"""Synchronous communication: direct HTTP call to the equipment-service.

The equipment catalogue changes rarely, so this service does not keep a copy of it; when
a loan is created it asks the equipment-service directly whether the item exists:

  GET http://equipment-service:8000/equipment/{id}   200 -> exists, 404 -> unknown

Timeouts: 1 s to connect, 3 s for the answer. A GET is safe to repeat, so after a network
error, a timeout or a 5xx answer it is tried once more (not when the host name is unknown,
i.e. the container is stopped: Docker's DNS needs seconds to say so, and it will not change); then Unavailable is raised and the
API answers 503 without creating the loan (the client can simply try again).

Tracing: every attempt is a CLIENT span (a retry shows as a second span) and sends the trace
context in the traceparent header, so the equipment-service's work appears in the same trace.
"""
import logging
import os
import socket

import httpx
from opentelemetry.trace import SpanKind, StatusCode

from .tracing import inject, tracer

EQUIPMENT_SERVICE_URL = os.getenv("EQUIPMENT_SERVICE_URL", "http://localhost:8001")
TIMEOUT = httpx.Timeout(3.0, connect=1.0)
client = httpx.Client(base_url=EQUIPMENT_SERVICE_URL, timeout=TIMEOUT)   # replaced in tests
log = logging.getLogger("uvicorn.error")


class Unavailable(Exception):
    """The equipment-service did not answer (down, timeout, or server error)."""


def _unknown_host(exc: BaseException | None) -> bool:
    """The host name does not resolve: in Docker this means the container is not running."""
    while exc is not None:
        if isinstance(exc, socket.gaierror):
            return True
        exc = exc.__cause__ or exc.__context__
    return False


def equipment_exists(eid: int, request_id: str | None = None) -> bool:
    problem = ""
    for attempt in (1, 2):
        with tracer.start_as_current_span(
                "GET equipment-service /equipment/{id}", kind=SpanKind.CLIENT,
                attributes={"http.request.method": "GET", "server.address": "equipment-service",
                            "url.template": "/equipment/{id}", "equipment.id": eid,
                            "retry.attempt": attempt}) as span:
            headers = inject({"X-Request-ID": request_id} if request_id else {})
            try:
                r = client.get(f"/equipment/{eid}", headers=headers)
            except httpx.TransportError as exc:          # connection refused, DNS, timeout ...
                problem = "host not found" if _unknown_host(exc) else type(exc).__name__
            else:
                span.set_attribute("http.response.status_code", r.status_code)
                if r.status_code == 200:
                    return True
                if r.status_code == 404:
                    return False
                problem = f"HTTP {r.status_code}"
            span.set_status(StatusCode.ERROR, problem)
        log.warning("loan-service: equipment-service call failed (%s), attempt %d, request %s",
                    problem, attempt, request_id or "-")
        if problem == "host not found" or problem.startswith("HTTP 4"):
            break                                    # stopped container or a 4xx: asking again will not help
    raise Unavailable(problem)
