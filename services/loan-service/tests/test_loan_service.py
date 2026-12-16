"""Unit tests of the loan-service on its own: the equipment-service is replaced by a stub,
so this service can be built and tested without the other one (cd services/loan-service && pytest)."""
import json
import socket
import sqlite3
import sys
import threading
from contextlib import closing

import httpx
import pytest
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind, StatusCode

from loan_service import equipment_client, events, main, tracing
from loan_service.db import Database, store


class EquipmentServiceStub:
    """Pretends to be the equipment-service: knows items 1 and 2, can be down or time out once."""

    def __init__(self):
        self.items = {1, 2}
        self.down = False
        self.gone = False
        self.timeouts = 0          # how many calls should time out before it answers
        self.calls = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        if self.down:
            raise httpx.ConnectError("connection refused", request=request)
        if self.gone:                                       # container stopped: the name does not resolve
            try:
                raise socket.gaierror(-5, "No address associated with hostname")
            except socket.gaierror as exc:
                raise httpx.ConnectError("name resolution failed", request=request) from exc
        if self.timeouts:
            self.timeouts -= 1
            raise httpx.ReadTimeout("timed out", request=request)
        eid = int(request.url.path.rsplit("/", 1)[1])
        if eid in self.items:
            return httpx.Response(200, json={"id": eid, "name": f"Item {eid}", "description": ""})
        return httpx.Response(404, json={"detail": f"Equipment {eid} not found"})


@pytest.fixture
def equipment(monkeypatch):
    stub = EquipmentServiceStub()
    monkeypatch.setattr(equipment_client, "client", httpx.Client(
        base_url="http://equipment-service:8000", transport=httpx.MockTransport(stub.handle)))
    return stub


@pytest.fixture
def client(tmp_path, monkeypatch, equipment):
    monkeypatch.delenv("RABBITMQ_URL", raising=False)
    monkeypatch.setattr(store, "path", str(tmp_path / "loans.db"))
    with TestClient(main.app) as c:
        yield c


def loan(c, eid, f, t, **kw):
    return c.post("/loans", json={"equipment_id": eid, "date_from": f, "date_to": t}, **kw)


def outbox():
    with closing(sqlite3.connect(store.path)) as conn:
        return [(key, json.loads(body)) for key, body in conn.execute("SELECT routing_key, body FROM outbox ORDER BY id")]


# ---------- tracing: spans are collected in memory instead of being sent to Jaeger ----------

TRACE = "0af7651916cd43dd8448eb211c80319c"
TRACEPARENT = f"00-{TRACE}-b7ad6b7169203331-01"     # as the gateway would send it
_exporter = InMemorySpanExporter()
tracing.provider.add_span_processor(SimpleSpanProcessor(_exporter))


@pytest.fixture
def spans():
    _exporter.clear()
    return _exporter


def span(spans, name):
    return next(s for s in spans.get_finished_spans() if s.name == name)


def ids(traceparent):
    """(trace id, parent span id) of a traceparent header."""
    return tuple(traceparent.split("-")[1:3])


def test_overlap_rejected_and_adjacent_allowed(client):
    assert loan(client, 1, "2030-01-10", "2030-01-15").status_code == 201
    assert loan(client, 1, "2030-01-15", "2030-01-20").status_code == 409   # shares the 15th
    assert loan(client, 1, "2030-01-01", "2030-01-31").status_code == 409   # encloses
    assert loan(client, 1, "2030-01-16", "2030-01-20").status_code == 201   # next day is fine
    assert loan(client, 2, "2030-01-10", "2030-01-15").status_code == 201   # other item is independent


def test_change_and_cancel(client):
    a = loan(client, 1, "2030-02-01", "2030-02-05").json()["id"]
    b = loan(client, 1, "2030-02-10", "2030-02-12").json()["id"]
    assert client.patch(f"/loans/{b}", json={"date_from": "2030-02-04"}).status_code == 409
    assert client.patch(f"/loans/{a}", json={"date_to": "2030-02-06"}).status_code == 200  # own range ignored
    assert client.post(f"/loans/{a}/cancel").json()["status"] == "cancelled"
    assert client.patch(f"/loans/{b}", json={"date_from": "2030-02-04"}).status_code == 200
    assert [x["id"] for x in client.get("/loans").json()] == [b]


def test_cancel_frees_dates_and_cancelled_loan_is_locked(client):
    lid = loan(client, 1, "2030-04-01", "2030-04-05").json()["id"]
    assert loan(client, 1, "2030-04-03", "2030-04-04").status_code == 409
    client.post(f"/loans/{lid}/cancel")
    assert loan(client, 1, "2030-04-03", "2030-04-04").status_code == 201   # dates are free again
    assert client.patch(f"/loans/{lid}", json={"borrower": "bob"}).status_code == 409   # cancelled
    assert len(client.get("/loans", params={"include_cancelled": True}).json()) == 2


def test_input_rules(client):
    lid = loan(client, 1, "2030-05-01", "2030-05-05").json()["id"]
    assert loan(client, 1, "2030-05-10", "2030-05-01").status_code == 422                  # end before start
    assert client.patch(f"/loans/{lid}", json={"date_to": "2030-04-30"}).status_code == 422
    r = client.get("/loans/999")
    assert r.status_code == 404 and r.json() == {"detail": "Loan 999 not found"}


# ---------- direct communication with the equipment-service ----------

def test_unknown_equipment_is_rejected(client, equipment):
    r = loan(client, 7, "2030-01-01", "2030-01-02", headers={"X-Request-ID": "req-42"})
    assert r.status_code == 404 and r.json() == {"detail": "Equipment 7 not found"}
    assert equipment.calls[0].url.path == "/equipment/7"
    assert equipment.calls[0].headers["X-Request-ID"] == "req-42"    # the request id travels along
    assert client.get("/loans").json() == [] and outbox() == []


def test_equipment_service_down_gives_503_and_saves_nothing(client, equipment):
    equipment.down = True
    r = loan(client, 1, "2030-01-01", "2030-01-02")
    assert r.status_code == 503 and "equipment service is unavailable" in r.json()["detail"]
    assert len(equipment.calls) == 2                       # tried once more before giving up
    assert client.get("/loans").json() == [] and outbox() == []
    equipment.down = False
    assert loan(client, 1, "2030-01-01", "2030-01-02").status_code == 201   # works again when it is back



def test_bulkhead_refuses_at_once_when_too_many_wait_for_the_equipment_service(client, equipment, monkeypatch):
    # all slots taken by requests still waiting for a slow equipment-service
    monkeypatch.setattr(equipment_client, "slots", threading.BoundedSemaphore(1))
    equipment_client.slots.acquire()
    r = loan(client, 1, "2030-01-01", "2030-01-02")
    assert r.status_code == 503 and equipment.calls == []        # refused without asking (no thread waits)
    assert client.get("/loans").status_code == 200                # what does not need it keeps working
    equipment_client.slots.release()
    assert loan(client, 1, "2030-01-01", "2030-01-02").status_code == 201

def test_a_stopped_equipment_service_is_not_asked_twice(client, equipment):
    equipment.gone = True
    assert loan(client, 1, "2030-01-01", "2030-01-02").status_code == 503
    assert len(equipment.calls) == 1


def test_a_timeout_is_retried_once(client, equipment):
    equipment.timeouts = 1
    assert loan(client, 1, "2030-01-01", "2030-01-02").status_code == 201
    assert len(equipment.calls) == 2


def test_rest_of_the_api_works_without_the_equipment_service(client, equipment):
    lid = loan(client, 1, "2030-01-01", "2030-01-05").json()["id"]
    equipment.down = True
    calls = len(equipment.calls)
    assert client.get("/loans").status_code == 200
    assert client.patch(f"/loans/{lid}", json={"date_to": "2030-01-06"}).status_code == 200
    assert client.post(f"/loans/{lid}/cancel").status_code == 200
    assert len(equipment.calls) == calls                   # only creating a loan needs it


# ---------- asynchronous communication: loan events in the outbox ----------

def test_every_change_is_published_with_a_growing_version(client):
    lid = loan(client, 1, "2030-01-01", "2030-01-05").json()["id"]
    client.patch(f"/loans/{lid}", json={"date_to": "2030-01-06"})
    client.post(f"/loans/{lid}/cancel")
    client.post(f"/loans/{lid}/cancel")                     # already cancelled: no new event
    assert [(k, e["version"], e["status"]) for k, e in outbox()] == [
        ("loan.created", 1, "active"), ("loan.changed", 2, "active"), ("loan.cancelled", 3, "cancelled")]
    assert outbox()[1][1]["date_to"] == "2030-01-06"


def test_list_shows_the_fields_of_a_loan(client):
    # the list is sent without going through the Loan model: it must still look exactly like one
    lid = loan(client, 1, "2030-01-01", "2030-01-02").json()["id"]
    assert client.get("/loans").json() == [client.get(f"/loans/{lid}").json()]
    assert set(client.get("/loans").json()[0]) == set(main.Loan.model_fields)

def test_outbox_keeps_events_until_the_broker_takes_them(client):
    loan(client, 1, "2030-01-01", "2030-01-02")

    def broker_down(key, body, headers):
        raise ConnectionError("broker down")

    with pytest.raises(ConnectionError):
        events.drain_outbox(store, broker_down)
    assert events.pending(store) == 1                       # not lost
    sent = []
    assert events.drain_outbox(store, lambda key, body, headers: sent.append(key)) == 1
    assert sent == ["loan.created"] and events.pending(store) == 0


def test_outbox_marks_the_events_sent_before_a_failure(client):
    for day in ("01", "05", "09"):
        assert loan(client, 1, f"2030-01-{day}", f"2030-01-{day}").status_code == 201
    sent = []

    def broker_fails_on_the_third(key, body, headers):
        if len(sent) == 2:
            raise ConnectionError("broker down")
        sent.append(key)

    with pytest.raises(ConnectionError):
        events.drain_outbox(store, broker_fails_on_the_third)
    assert events.pending(store) == 1                       # only the third is sent again


def test_database_uses_a_write_ahead_log(client):
    # readers do not wait for writers (documentation/performance.md)
    with store.connect() as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


@pytest.mark.skipif(sys.platform == "win32", reason="the publisher lock uses fcntl (Linux, as in Docker)")
def test_only_one_worker_process_sends_the_events(tmp_path, monkeypatch):
    # with several worker processes each starts a publisher; one holds the lock, the others stand by
    # (two publishers in one process take the same file lock the way two processes would)
    monkeypatch.setattr(events, "STANDBY_RETRY_SECONDS", 0.05)
    db = Database(str(tmp_path / "loans.db"))
    first, second = events.Publisher("amqp://unused", db), events.Publisher("amqp://unused", db)
    assert first._take_turn() and not first.standby
    waiting = threading.Thread(target=second._take_turn)
    waiting.start()
    waiting.join(0.3)
    assert waiting.is_alive() and second.standby            # the second one waits
    first._lock_file.close()                                # the first process ends
    waiting.join(2)
    assert not waiting.is_alive() and not second.standby    # the second one took over
    second.stopping.set()
    second._lock_file.close()


# ---------- internal API used by the equipment-service ----------

def test_release_equipment_refuses_while_it_has_active_loans(client):
    lid = loan(client, 1, "2999-01-01", "2999-01-05").json()["id"]
    r = client.delete("/internal/equipment/1/loans")
    assert r.status_code == 409 and "1 active/upcoming loan(s)" in r.json()["detail"]
    client.post(f"/loans/{lid}/cancel")
    loan(client, 2, "2999-01-01", "2999-01-05")             # other item untouched
    r = client.delete("/internal/equipment/1/loans", headers={"X-Request-ID": "req-9"})
    assert r.json() == {"equipment_id": 1, "deleted_loans": 1}
    assert client.get(f"/loans/{lid}").status_code == 404   # history removed
    assert outbox()[-1] == ("loan.deleted", {"id": lid, "equipment_id": 1, "borrower": "", "date_from": "2999-01-01",
                                             "date_to": "2999-01-05", "status": "deleted", "version": 3,
                                             "request_id": "req-9"})
    assert client.delete("/internal/equipment/1/loans").json()["deleted_loans"] == 0   # idempotent
    assert len(client.get("/loans").json()) == 1


def test_no_loan_for_an_item_that_is_being_removed(client, equipment):
    # the race from the code review: the loan-service checked a moment ago that item 1 exists
    # (the stub still says so), but in the meantime the equipment-service released it for removal
    assert client.delete("/internal/equipment/1/loans").status_code == 200
    r = loan(client, 1, "2030-01-01", "2030-01-02")
    assert r.status_code == 404 and len(equipment.calls) == 1 and outbox() == []
    assert loan(client, 2, "2030-01-01", "2030-01-02").status_code == 201   # other items unaffected


def test_events_carry_the_request_id(client):
    lid = loan(client, 1, "2030-01-01", "2030-01-05", headers={"X-Request-ID": "req-1"}).json()["id"]
    client.post(f"/loans/{lid}/cancel", headers={"X-Request-ID": "req-2"})
    assert [e["request_id"] for _, e in outbox()] == ["req-1", "req-2"]


def test_past_loans_do_not_block_removal(client):
    loan(client, 1, "2000-01-01", "2000-01-02")
    assert client.delete("/internal/equipment/1/loans").json()["deleted_loans"] == 1


def test_internal_api_is_not_part_of_the_public_contract(client):
    paths = client.get("/api/openapi/loans.json").json()["paths"]
    assert not [p for p in paths if p.startswith("/internal")]


def test_health_and_service_header(client):
    assert client.get("/health").json() == {"status": "ok", "service": "loan-service",
                                             "broker": "disabled", "outbox_pending": 0}
    assert client.get("/loans").headers["X-Service"] == "loan-service"


def test_data_persists_across_restart(client):
    loan(client, 1, "2030-01-01", "2030-01-02")
    with TestClient(main.app) as c2:                       # new app lifecycle, same database file
        assert len(c2.get("/loans").json()) == 1


def test_tables_of_earlier_versions_are_removed(tmp_path):
    # a database upgraded from checkpoint 5 still had tables this service no longer owns
    old = Database(str(tmp_path / "old.db"))
    with closing(sqlite3.connect(old.path)) as conn:
        conn.executescript("CREATE TABLE equipment_copy (id INTEGER)")
    old.init()
    with closing(sqlite3.connect(old.path)) as conn:
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert not names & {'equipment_copy'}


def test_a_loan_continues_the_callers_trace_into_the_equipment_service(client, equipment, spans):
    r = loan(client, 1, "2030-01-01", "2030-01-02", headers={"traceparent": TRACEPARENT, "X-Request-ID": "req-3"})
    assert r.headers["X-Trace-ID"] == TRACE                                  # find it in Jaeger
    server, call = span(spans, "POST /loans"), span(spans, "GET equipment-service /equipment/{id}")
    assert server.kind == SpanKind.SERVER and format(server.parent.span_id, "016x") == "b7ad6b7169203331"
    assert server.attributes["request.id"] == "req-3" and server.attributes["loan.id"] == r.json()["id"]
    assert call.kind == SpanKind.CLIENT and call.parent.span_id == server.context.span_id
    # the equipment-service is told to continue this trace, under our CLIENT span
    assert ids(equipment.calls[0].headers["traceparent"]) == (TRACE, format(call.context.span_id, "016x"))


def test_a_retry_shows_as_a_second_span(client, equipment, spans):
    equipment.timeouts = 1
    assert loan(client, 1, "2030-01-01", "2030-01-02").status_code == 201
    calls = [s for s in spans.get_finished_spans() if s.kind == SpanKind.CLIENT]
    assert [(s.attributes["retry.attempt"], s.status.status_code) for s in calls] == [
        (1, StatusCode.ERROR), (2, StatusCode.UNSET)]
    assert calls[0].status.description == "ReadTimeout"


def test_the_event_carries_the_trace_to_the_consumer(client, spans):
    loan(client, 1, "2030-01-01", "2030-01-02", headers={"traceparent": TRACEPARENT})
    headers = []
    events.drain_outbox(store, lambda key, body, h: headers.append(h))      # later, in the publisher thread
    server, producer = span(spans, "POST /loans"), span(spans, "loan.created publish")
    assert producer.kind == SpanKind.PRODUCER and producer.parent.span_id == server.context.span_id
    assert producer.context.trace_id == int(TRACE, 16)
    assert producer.attributes["messaging.destination.name"] == "lending.events"
    assert ids(headers[0]["traceparent"]) == (TRACE, format(producer.context.span_id, "016x"))


def test_health_checks_are_not_traced(client, spans):
    client.get("/health")
    assert spans.get_finished_spans() == ()
