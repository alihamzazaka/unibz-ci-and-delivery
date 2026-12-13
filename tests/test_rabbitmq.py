"""Both services exchanging loan events through a real RabbitMQ (skipped unless RABBITMQ_URL is set;
GitLab CI and GitHub Actions start a RabbitMQ service container for it)."""
import os
import time
import uuid

import pytest
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind

from equipment_service import loan_client, loan_events
from equipment_service import main as equipment_main
from equipment_service import tracing as equipment_tracing
from equipment_service.db import store as equipment_db
from loan_service import equipment_client, events
from loan_service import main as loan_main
from loan_service.db import store as loan_db

pytestmark = pytest.mark.skipif(not os.getenv("RABBITMQ_URL"), reason="needs a RabbitMQ broker (set RABBITMQ_URL)")


def wait_for(check, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.1)
    raise AssertionError("condition not reached in time")


def test_loan_events_flow_through_rabbitmq(tmp_path, monkeypatch):
    spans = InMemorySpanExporter()
    equipment_tracing.provider.add_span_processor(SimpleSpanProcessor(spans))
    # a fresh exchange and queues per run, so this never mixes with a running application
    run = uuid.uuid4().hex[:8]
    monkeypatch.setattr(events, "EXCHANGE", f"test-{run}.events")
    monkeypatch.setattr(loan_events, "EXCHANGE", f"test-{run}.events")
    monkeypatch.setattr(loan_events, "DEAD_LETTER", f"test-{run}.dead-letter")
    monkeypatch.setattr(loan_events, "QUEUE_PREFIX", f"test-{run}.")
    monkeypatch.setattr(equipment_db, "path", str(tmp_path / "equipment.db"))
    monkeypatch.setattr(loan_db, "path", str(tmp_path / "loans.db"))
    with TestClient(equipment_main.app) as eq, TestClient(loan_main.app) as lo:
        monkeypatch.setattr(equipment_client, "client", eq)
        monkeypatch.setattr(loan_client, "client", lo)
        # in CI the broker may still be starting: both sides retry with back-off
        wait_for(lambda: eq.get("/health").json()["broker"] == "connected"
                 and lo.get("/health").json()["broker"] == "connected", timeout=90)
        eid = eq.post("/equipment", json={"name": "Camera"}).json()["id"]
        r = lo.post("/loans", json={"equipment_id": eid, "date_from": "2999-03-01", "date_to": "2999-03-05"})
        lid = r.json()["id"]
        search = {"from": "2999-03-02", "to": "2999-03-02"}
        wait_for(lambda: eq.get("/equipment/search", params=search).json() == [])      # loan.created arrived
        # the trace context travelled in the AMQP message headers: the consumer continued the request's trace
        consumer = next(s for s in spans.get_finished_spans() if s.name == "loan.created process")
        assert consumer.kind == SpanKind.CONSUMER
        assert format(consumer.context.trace_id, "032x") == r.headers["X-Trace-ID"]
        lo.post(f"/loans/{lid}/cancel")
        wait_for(lambda: len(eq.get("/equipment/search", params=search).json()) == 1)  # loan.cancelled arrived
        assert events.pending(loan_db) == 0
