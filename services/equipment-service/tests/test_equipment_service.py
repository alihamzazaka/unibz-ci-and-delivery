"""Unit tests of the equipment-service on its own: the loan-service is replaced by a stub and
loan events are fed in directly, so this service can be built and tested without the other one
(cd services/equipment-service && pytest)."""
from contextlib import closing
import json
import socket
import sqlite3

import httpx
import pytest
from fastapi.testclient import TestClient

from equipment_service import loan_client, loan_events, main
from equipment_service.db import Database, store


class LoanServiceStub:
    """Pretends to be the loan-service's internal API."""

    def __init__(self):
        self.busy = set()          # equipment ids that still have active/upcoming loans
        self.down = False
        self.gone = False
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
        eid = int(request.url.path.split("/")[3])          # /internal/equipment/{eid}/loans
        if eid in self.busy:
            return httpx.Response(409, json={"detail": f"Equipment {eid} has 1 active/upcoming loan(s); "
                                                       "cancel them first"})
        return httpx.Response(200, json={"equipment_id": eid, "deleted_loans": 0})


@pytest.fixture
def loans(monkeypatch):
    stub = LoanServiceStub()
    monkeypatch.setattr(loan_client, "client", httpx.Client(
        base_url="http://loan-service:8000", transport=httpx.MockTransport(stub.handle)))
    return stub


@pytest.fixture
def client(tmp_path, monkeypatch, loans):
    monkeypatch.delenv("RABBITMQ_URL", raising=False)
    monkeypatch.setattr(store, "path", str(tmp_path / "equipment.db"))
    with TestClient(main.app) as c:
        yield c


def add(c, name="Drill"):
    return c.post("/equipment", json={"name": name, "description": "x"}).json()["id"]


def booked(loan_id, eid, f, t, status="active", version=1):
    """A loan event as the loan-service publishes it."""
    loan_events.apply(store, {"id": loan_id, "equipment_id": eid, "borrower": "", "date_from": f,
                              "date_to": t, "status": status, "version": version})


def search(c, f, t):
    return [e["id"] for e in c.get("/equipment/search", params={"from": f, "to": t}).json()]


def test_equipment_crud(client, loans):
    eid = add(client)
    assert client.get(f"/equipment/{eid}").json()["name"] == "Drill"
    assert client.patch(f"/equipment/{eid}", json={"name": "Hammer"}).json()["name"] == "Hammer"
    assert client.get("/equipment").json() == [{"id": eid, "name": "Hammer", "description": "x"}]
    assert client.delete(f"/equipment/{eid}", headers={"X-Request-ID": "req-7"}).status_code == 204
    assert client.get(f"/equipment/{eid}").status_code == 404
    call = loans.calls[0]                                   # asked the loan-service first
    assert (call.method, call.url.path) == ("DELETE", f"/internal/equipment/{eid}/loans")
    assert call.headers["X-Request-ID"] == "req-7"


def test_input_rules(client):
    assert client.post("/equipment", json={"name": ""}).status_code == 422
    assert client.get("/equipment/search", params={"from": "2030-05-10", "to": "2030-05-01"}).status_code == 422
    r = client.get("/equipment/999")
    assert r.status_code == 404 and r.json() == {"detail": "Equipment 999 not found"}


# ---------- direct communication with the loan-service (removing an item) ----------

def test_removal_is_refused_while_the_item_has_loans(client, loans):
    eid = add(client)
    loans.busy.add(eid)
    r = client.delete(f"/equipment/{eid}")
    assert r.status_code == 409 and "active/upcoming loan" in r.json()["detail"]
    assert client.get(f"/equipment/{eid}").status_code == 200      # kept


def test_removal_gives_503_and_keeps_the_item_when_the_loan_service_is_down(client, loans):
    eid = add(client)
    loans.down = True
    r = client.delete(f"/equipment/{eid}")
    assert r.status_code == 503 and "Nothing was removed" in r.json()["detail"]
    assert len(loans.calls) == 2                                    # tried once more
    assert client.get(f"/equipment/{eid}").status_code == 200       # kept
    loans.down = False
    assert client.delete(f"/equipment/{eid}").status_code == 204    # works again when it is back


def test_a_stopped_loan_service_is_not_asked_twice(client, loans):
    eid = add(client)
    loans.gone = True
    assert client.delete(f"/equipment/{eid}").status_code == 503
    assert len(loans.calls) == 1
    assert client.get(f"/equipment/{eid}").status_code == 200

def test_unknown_item_is_not_sent_to_the_loan_service(client, loans):
    assert client.delete("/equipment/42").status_code == 404
    assert loans.calls == []


def test_the_api_works_without_the_loan_service(client, loans):
    loans.down = True
    eid = add(client)
    assert client.patch(f"/equipment/{eid}", json={"name": "Saw"}).status_code == 200
    assert search(client, "2030-01-01", "2030-01-02") == [eid]
    assert loans.calls == []                                        # only removal needs it


# ---------- asynchronous communication: loan events keep booking_copy ----------

def test_search_uses_the_booked_dates_from_loan_events(client):
    e1, e2 = add(client, "Camera"), add(client, "Tripod")
    booked(1, e1, "2030-03-01", "2030-03-10")
    assert search(client, "2030-03-05", "2030-03-06") == [e2]
    assert search(client, "2030-03-10", "2030-03-12") == [e2]       # inclusive end date
    assert search(client, "2030-03-11", "2030-03-12") == [e1, e2]
    booked(1, e1, "2030-03-01", "2030-03-10", status="cancelled", version=2)
    assert search(client, "2030-03-05", "2030-03-06") == [e1, e2]   # cancelled loan frees the dates


def test_loan_events_are_idempotent_and_ignore_older_versions(client):
    eid = add(client)
    booked(1, eid, "2030-01-01", "2030-01-05", status="cancelled", version=2)
    booked(1, eid, "2030-01-01", "2030-01-05", status="active", version=1)      # late, older event
    booked(1, eid, "2030-01-01", "2030-01-05", status="cancelled", version=2)   # duplicate
    assert search(client, "2030-01-02", "2030-01-02") == [eid]
    booked(1, eid, "2030-01-01", "2030-01-05", status="deleted", version=3)
    with store.connect() as conn:
        assert [tuple(r) for r in conn.execute("SELECT loan_id, status, version FROM booking_copy")] == [
            (1, "deleted", 3)]


class FakeChannel:
    def __init__(self):
        self.acked, self.nacked = [], []

    def basic_ack(self, tag):
        self.acked.append(tag)

    def basic_nack(self, tag, requeue):
        self.nacked.append((tag, requeue))


class Delivery:
    def __init__(self, tag):
        self.delivery_tag, self.routing_key = tag, "loan.created"


def event(loan_id, eid, **extra):
    return json.dumps({"id": loan_id, "equipment_id": eid, "borrower": "", "date_from": "2030-01-01",
                       "date_to": "2030-01-05", "status": "active", "version": 1,
                       "request_id": "req-7", **extra}).encode()


def test_consumer_acks_retries_or_dead_letters(client, monkeypatch):
    eid = add(client)
    consumer, ch = loan_events.Consumer("amqp://unused", store), FakeChannel()
    monkeypatch.setattr(loan_events.time, "sleep", lambda s: None)
    consumer._on_message(ch, Delivery(1), None, event(1, eid))          # fields it does not use are ignored
    assert ch.acked == [1] and search(client, "2030-01-02", "2030-01-02") == []

    real_apply = loan_events.apply
    def locked(*args):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(loan_events, "apply", locked)
    consumer._on_message(ch, Delivery(2), None, event(2, eid))
    assert ch.nacked == [(2, True)]                                     # temporary: back into the queue
    monkeypatch.setattr(loan_events, "apply", real_apply)

    consumer._on_message(ch, Delivery(3), None, b"not json")
    consumer._on_message(ch, Delivery(4), None, json.dumps({"id": 4}).encode())
    assert ch.nacked[1:] == [(3, False), (4, False)]                    # never processable: dead letter


def test_health_and_service_header(client):
    assert client.get("/health").json() == {"status": "ok", "service": "equipment-service", "broker": "disabled"}
    assert client.get("/equipment").headers["X-Service"] == "equipment-service"


def test_data_persists_across_restart(client):
    add(client, "Projector")
    with TestClient(main.app) as c2:                       # new app lifecycle, same database file
        assert c2.get("/equipment").json()[0]["name"] == "Projector"


def test_tables_of_earlier_versions_are_removed(tmp_path):
    # a database upgraded from checkpoint 5 still had tables this service no longer owns
    old = Database(str(tmp_path / "old.db"))
    with closing(sqlite3.connect(old.path)) as conn:
        conn.executescript("CREATE TABLE outbox (id INTEGER); CREATE TABLE equipment_copy (id INTEGER)")
    old.init()
    with closing(sqlite3.connect(old.path)) as conn:
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert not names & {'equipment_copy', 'outbox'}

