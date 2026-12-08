"""System tests: both real services together, as in Docker Compose.

* The direct HTTP calls between the services go to the real other service (TestClient).
* RabbitMQ is replaced by an in-memory broker that moves the loan-service's outbox events
  to the equipment-service; tests/test_rabbitmq.py does the same with a real RabbitMQ.
"""
from contextlib import closing
import json
import sqlite3
from pathlib import Path

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient

from equipment_service import loan_client, loan_events
from equipment_service import main as equipment_main
from equipment_service.db import store as equipment_db
from loan_service import equipment_client, events
from loan_service import main as loan_main
from loan_service.db import store as loan_db


class Broker:
    """Test stand-in for RabbitMQ: delivers loan.* events from the loan-service to the equipment-service."""

    def __init__(self):
        self.delivered = []

    def send(self, routing_key, body):
        self.delivered.append(routing_key)
        loan_events.apply(equipment_db, json.loads(body))

    def deliver(self):
        while events.drain_outbox(loan_db, self.send):
            pass


class Gateway:
    """Test stand-in for the nginx gateway: sends each request to the service that owns the URL.
    By default the broker delivers the events after each request (auto_deliver=False to see the delay)."""

    def __init__(self, equipment, loans, broker):
        self.routes = {"/equipment": equipment, "/loans": loans}
        self.broker, self.auto_deliver = broker, True

    def __getattr__(self, method):  # get, post, patch, delete
        def call(path, **kw):
            service = next(c for prefix, c in self.routes.items() if path.startswith(prefix))
            response = getattr(service, method)(path, **kw)
            if self.auto_deliver:
                self.broker.deliver()
            return response
        return call


@pytest.fixture
def services(tmp_path, monkeypatch):
    monkeypatch.delenv("RABBITMQ_URL", raising=False)
    monkeypatch.setattr(equipment_db, "path", str(tmp_path / "equipment.db"))
    monkeypatch.setattr(loan_db, "path", str(tmp_path / "loans.db"))
    with TestClient(equipment_main.app) as eq, TestClient(loan_main.app) as lo:
        # direct calls between the services reach the real other service
        monkeypatch.setattr(equipment_client, "client", eq)
        monkeypatch.setattr(loan_client, "client", lo)
        yield eq, lo


@pytest.fixture
def broker():
    return Broker()


@pytest.fixture
def client(services, broker):
    return Gateway(*services, broker)


def add(c, name="Drill"):
    return c.post("/equipment", json={"name": name, "description": "x"}).json()["id"]


def loan(c, eid, f, t, **kw):
    return c.post("/loans", json={"equipment_id": eid, "date_from": f, "date_to": t}, **kw)


def search(c, f, t):
    return [e["id"] for e in c.get("/equipment/search", params={"from": f, "to": t}).json()]


def tables(path):
    with closing(sqlite3.connect(path)) as conn:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")} - {"sqlite_sequence"}


def test_each_service_has_its_own_database(client):
    add(client)
    assert equipment_db.path != loan_db.path
    assert tables(equipment_db.path) == {"equipment", "booking_copy"}
    assert tables(loan_db.path) == {"loan", "outbox", "removed_equipment"}


def test_a_loan_needs_existing_equipment_checked_directly(client):
    eid = add(client)
    assert loan(client, eid, "2030-01-01", "2030-01-02").status_code == 201   # no waiting for an event
    assert loan(client, 999, "2030-01-01", "2030-01-02").status_code == 404


def test_overlap_rule_end_to_end(client):
    eid = add(client)
    assert loan(client, eid, "2030-01-10", "2030-01-15").status_code == 201
    assert loan(client, eid, "2030-01-15", "2030-01-20").status_code == 409
    assert loan(client, eid, "2030-01-16", "2030-01-20").status_code == 201


def test_search_follows_loan_events(client, broker):
    e1, e2 = add(client, "Camera"), add(client, "Tripod")
    client.auto_deliver = False
    lid = loan(client, e1, "2030-03-01", "2030-03-10").json()["id"]
    assert search(client, "2030-03-05", "2030-03-06") == [e1, e2]   # event not delivered yet
    broker.deliver()
    assert broker.delivered == ["loan.created"]
    assert search(client, "2030-03-05", "2030-03-06") == [e2]
    client.post(f"/loans/{lid}/cancel")
    broker.deliver()
    assert search(client, "2030-03-05", "2030-03-06") == [e1, e2]


def test_loan_events_follow_the_documented_contract(client, broker):
    """documentation/asyncapi-loan-events.yaml: what the loan-service sends and the equipment-service reads."""
    spec = yaml.safe_load((Path(__file__).parent.parent / "documentation" / "asyncapi-loan-events.yaml")
                          .read_text(encoding="utf-8"))
    payload = spec["components"]["messages"]["loanEvent"]["payload"]
    eid = add(client)
    lid = loan(client, eid, "2030-03-01", "2030-03-10", headers={"X-Request-ID": "req-5"}).json()["id"]
    client.patch(f"/loans/{lid}", json={"date_to": "2030-03-11"})
    client.post(f"/loans/{lid}/cancel")
    assert client.delete(f"/equipment/{eid}").status_code == 204
    with closing(sqlite3.connect(loan_db.path)) as conn:
        sent = [(k, json.loads(b)) for k, b in conn.execute("SELECT routing_key, body FROM outbox ORDER BY id")]
    assert [k for k, _ in sent] == ["loan.created", "loan.changed", "loan.cancelled", "loan.deleted"]
    for _, body in sent:
        assert set(body) == set(payload["properties"]) == set(payload["required"])
        assert body["status"] in payload["properties"]["status"]["enum"]
    assert sent[0][1]["request_id"] == "req-5"
    assert broker.delivered == [k for k, _ in sent]          # the equipment-service accepted every one
    example = spec["components"]["messages"]["loanEvent"]["examples"][0]["payload"]
    assert set(example) == set(payload["properties"])


def test_removing_equipment_asks_the_loan_service(client, broker):
    eid = add(client)
    lid = loan(client, eid, "2999-01-01", "2999-01-05").json()["id"]
    r = client.delete(f"/equipment/{eid}")
    assert r.status_code == 409 and "active/upcoming loan" in r.json()["detail"]
    client.post(f"/loans/{lid}/cancel")
    assert client.delete(f"/equipment/{eid}").status_code == 204
    assert client.get(f"/loans/{lid}").status_code == 404                 # history removed in loan-service
    assert broker.delivered[-1] == "loan.deleted"                         # ... and in booking_copy
    assert loan(client, eid, "2999-02-01", "2999-02-02").status_code == 404


def test_removal_is_exact_even_before_the_event_arrives(client):
    """The removal check asks the loan-service directly, so a loan made a moment ago counts."""
    eid = add(client)
    client.auto_deliver = False
    loan(client, eid, "2999-01-01", "2999-01-05")
    assert client.delete(f"/equipment/{eid}").status_code == 409


def test_loan_service_down_blocks_only_removal(client, monkeypatch):
    eid = add(client)

    def down(request):
        raise httpx.ConnectError("connection refused", request=request)

    monkeypatch.setattr(loan_client, "client", httpx.Client(base_url="http://loan-service:8000",
                                                            transport=httpx.MockTransport(down)))
    assert client.delete(f"/equipment/{eid}").status_code == 503
    assert client.get(f"/equipment/{eid}").status_code == 200
    assert search(client, "2030-01-01", "2030-01-02") == [eid]


def test_equipment_service_down_blocks_only_new_loans(client, monkeypatch):
    eid = add(client)
    lid = loan(client, eid, "2030-01-01", "2030-01-05").json()["id"]

    def down(request):
        raise httpx.ConnectError("connection refused", request=request)

    monkeypatch.setattr(equipment_client, "client", httpx.Client(base_url="http://equipment-service:8000",
                                                                 transport=httpx.MockTransport(down)))
    assert loan(client, eid, "2030-02-01", "2030-02-05").status_code == 503
    assert client.patch(f"/loans/{lid}", json={"date_to": "2030-01-06"}).status_code == 200
    assert client.post(f"/loans/{lid}/cancel").status_code == 200
