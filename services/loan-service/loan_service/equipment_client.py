"""Synchronous communication: direct HTTP call to the equipment-service.

The equipment catalogue changes rarely, so this service does not keep a copy of it; when
a loan is created it asks the equipment-service directly whether the item exists:

  GET http://equipment-service:8000/equipment/{id}   200 -> exists, 404 -> unknown

Timeouts: 1 s to connect, 3 s for the answer. A GET is safe to repeat, so after a network
error, a timeout or a 5xx answer it is tried once more (not when the host name is unknown,
i.e. the container is stopped: Docker's DNS needs seconds to say so, and it will not change); then Unavailable is raised and the
API answers 503 without creating the loan (the client can simply try again).

Bulkhead: at most MAX_WAITING (10) requests wait for the equipment-service at a time; more get 503
at once, so a slow equipment-service cannot take every thread of this service (see below).

Tracing: every attempt is a CLIENT span (a retry shows as a second span) and sends the trace
context in the traceparent header, so the equipment-service's work appears in the same trace.
"""
import logging
import os
import socket
import threading
import time

import httpx
from opentelemetry import trace
from opentelemetry.trace import SpanKind, StatusCode

from .tracing import inject, tracer

EQUIPMENT_SERVICE_URL = os.getenv("EQUIPMENT_SERVICE_URL", "http://localhost:8001")
TIMEOUT = httpx.Timeout(3.0, connect=1.0)
client = httpx.Client(base_url=EQUIPMENT_SERVICE_URL, timeout=TIMEOUT)   # replaced in tests
log = logging.getLogger("uvicorn.error")


class Unavailable(Exception):
    """The equipment-service did not answer (down, timeout, server error, or too many waiting)."""


# Bulkhead (checkpoint 8): at most MAX_WAITING requests wait for the equipment-service at the same time.
# The API runs its endpoints on one pool of 40 threads. Without this limit an overloaded equipment-service
# kept all of them waiting (up to 2 x 3 s each), so even requests that do not need it timed out
# (documentation/performance.md). A request that finds no free slot gets 503 at once.
MAX_WAITING = int(os.getenv("EQUIPMENT_CALLS_MAX", "10"))
slots = threading.BoundedSemaphore(MAX_WAITING)
_rejected = {"count": 0, "logged": 0.0}


def _no_free_slot() -> "Unavailable":
    _rejected["count"] += 1
    trace.get_current_span().set_attribute("bulkhead.rejected", True)
    if time.monotonic() - _rejected["logged"] > 10:              # one line per 10 s, not one per request
        log.warning("loan-service: %d calls to the equipment-service refused since the last message: "
                    "%d already waiting for it", _rejected["count"], MAX_WAITING)
        _rejected.update(count=0, logged=time.monotonic())
    return Unavailable("too many requests waiting for it")


def _unknown_host(exc: BaseException | None) -> bool:
    """The host name does not resolve: in Docker this means the container is not running."""
    while exc is not None:
        if isinstance(exc, socket.gaierror):
            return True
        exc = exc.__cause__ or exc.__context__
    return False


def equipment_exists(eid: int, request_id: str | None = None) -> bool:
    if not slots.acquire(blocking=False):
        raise _no_free_slot()
    try:
        return _ask(eid, request_id)
    finally:
        slots.release()


def _ask(eid: int, request_id: str | None) -> bool:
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
