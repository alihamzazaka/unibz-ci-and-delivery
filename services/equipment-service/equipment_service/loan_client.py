"""Synchronous communication: direct HTTP call to the loan-service.

Equipment is removed rarely, and the answer must be exact at that moment (a loan created
a second ago counts), so this is asked directly instead of relying on the event copy:

  DELETE http://loan-service:8000/internal/equipment/{id}/loans
    200 {"deleted_loans": n}  -> the item has no active/upcoming loans; its history was removed
    409 {"detail": ...}       -> it still has active/upcoming loans

Timeouts: 1 s to connect, 3 s for the answer. The call is idempotent, so after a network
error, a timeout or a 5xx answer it is tried once more (not when the host name is unknown,
i.e. the container is stopped: Docker's DNS needs seconds to say so, and it will not change); then Unavailable is raised and
the API answers 503 without removing anything (nothing is left half done).
The internal path is not routed by the gateway, so users cannot call it.

Tracing: every attempt is a CLIENT span (a retry shows as a second span) and sends the trace
context in the traceparent header, so the loan-service's work appears in the same trace.
"""
import logging
import os
import socket

import httpx
from opentelemetry.trace import SpanKind, StatusCode

from .tracing import inject, tracer

LOAN_SERVICE_URL = os.getenv("LOAN_SERVICE_URL", "http://localhost:8002")
TIMEOUT = httpx.Timeout(3.0, connect=1.0)
client = httpx.Client(base_url=LOAN_SERVICE_URL, timeout=TIMEOUT)   # replaced in tests
log = logging.getLogger("uvicorn.error")


class Unavailable(Exception):
    """The loan-service did not answer (down, timeout, or server error)."""


class HasLoans(Exception):
    """The loan-service refused: the item still has active or upcoming loans."""


def _unknown_host(exc: BaseException | None) -> bool:
    """The host name does not resolve: in Docker this means the container is not running."""
    while exc is not None:
        if isinstance(exc, socket.gaierror):
            return True
        exc = exc.__cause__ or exc.__context__
    return False


def release_equipment(eid: int, request_id: str | None = None) -> int:
    problem = ""
    for attempt in (1, 2):
        with tracer.start_as_current_span(
                "DELETE loan-service /internal/equipment/{id}/loans", kind=SpanKind.CLIENT,
                attributes={"http.request.method": "DELETE", "server.address": "loan-service",
                            "url.template": "/internal/equipment/{id}/loans", "equipment.id": eid,
                            "retry.attempt": attempt},
                record_exception=False, set_status_on_exception=False) as span:   # 409 is an answer, not an error
            headers = inject({"X-Request-ID": request_id} if request_id else {})
            try:
                r = client.delete(f"/internal/equipment/{eid}/loans", headers=headers)
            except httpx.TransportError as exc:          # connection refused, DNS, timeout ...
                problem = "host not found" if _unknown_host(exc) else type(exc).__name__
            else:
                span.set_attribute("http.response.status_code", r.status_code)
                if r.status_code == 200:
                    return r.json()["deleted_loans"]
                if r.status_code == 409:
                    raise HasLoans(r.json()["detail"])
                problem = f"HTTP {r.status_code}"
            span.set_status(StatusCode.ERROR, problem)
        log.warning("equipment-service: loan-service call failed (%s), attempt %d, request %s",
                    problem, attempt, request_id or "-")
        if problem == "host not found" or problem.startswith("HTTP 4"):
            break                                    # stopped container or a 4xx: asking again will not help
    raise Unavailable(problem)
