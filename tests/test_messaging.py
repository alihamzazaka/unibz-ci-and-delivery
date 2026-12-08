"""Messaging around the services: broker outages, the real RabbitMQ, and the database split."""
import os
import sqlite3
import time
import uuid

import pytest
from fastapi.testclient import TestClient

from app import equipment_service, loan_service, messaging, migrate


@pytest.fixture
def databases(tmp_path, monkeypatch):
    monkeypatch.setattr(equipment_service.store, "path", str(tmp_path / "equipment.db"))
    monkeypatch.setattr(loan_service.store, "path", str(tmp_path / "loans.db"))
    return tmp_path


def wait_for(check, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.1)
    raise AssertionError("condition not reached in time")


def test_api_keeps_working_while_the_broker_is_down(databases, monkeypatch):
    monkeypatch.setenv("RABBITMQ_URL", "amqp://lending:lending@127.0.0.1:1/%2F?connection_attempts=1")
    with TestClient(equipment_service.app) as eq:
        assert eq.post("/equipment", json={"name": "Drill"}).status_code == 201
        assert eq.get("/equipment").json()[0]["name"] == "Drill"
        health = eq.get("/health").json()
        assert health["broker"] == "reconnecting"
        assert health["outbox_pending"] == 1      # the event waits in the outbox for the broker


@pytest.mark.skipif(not os.getenv("RABBITMQ_URL"), reason="needs a RabbitMQ broker (set RABBITMQ_URL)")
def test_events_flow_through_rabbitmq(databases, monkeypatch):
    # a fresh exchange and queues per run, so this never mixes with a running application
    run = uuid.uuid4().hex[:8]
    monkeypatch.setattr(messaging, "EXCHANGE", f"test-{run}.events")
    monkeypatch.setattr(messaging, "DEAD_LETTER", f"test-{run}.dead-letter")
    monkeypatch.setattr(messaging, "QUEUE_PREFIX", f"test-{run}.")
    with TestClient(equipment_service.app) as eq, TestClient(loan_service.app) as lo:
        # in CI the broker may still be starting: the workers retry with back-off
        wait_for(lambda: eq.get("/health").json()["broker"] == "connected"
                 and lo.get("/health").json()["broker"] == "connected", timeout=90)
        eid = eq.post("/equipment", json={"name": "Camera"}).json()["id"]
        body = {"equipment_id": eid, "date_from": "2999-03-01", "date_to": "2999-03-05"}
        # equipment.created reaches the loan-service's copy
        wait_for(lambda: lo.post("/loans", json=body).status_code == 201)
        # loan.created reaches the equipment-service's copy
        search = {"from": "2999-03-02", "to": "2999-03-02"}
        wait_for(lambda: eq.get("/equipment/search", params=search).json() == [])
        assert eq.delete(f"/equipment/{eid}").status_code == 409
        # equipment.updated changes the name the loan-service shows
        eq.patch(f"/equipment/{eid}", json={"name": "Camera body"})
        wait_for(lambda: lo.get("/loans").json()[0]["equipment_name"] == "Camera body")
        assert messaging.pending(equipment_service.store) == messaging.pending(loan_service.store) == 0


def test_migration_splits_the_shared_database(databases):
    legacy = databases / "lending.db"
    with sqlite3.connect(legacy) as conn:
        conn.executescript("""
            CREATE TABLE equipment (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, description TEXT);
            CREATE TABLE loan (id INTEGER PRIMARY KEY AUTOINCREMENT, equipment_id INTEGER, borrower TEXT,
                               date_from TEXT, date_to TEXT, status TEXT);
            INSERT INTO equipment (name, description) VALUES ('Camera', 'x'), ('Tripod', ''), ('Gone', '');
            DELETE FROM equipment WHERE name = 'Gone';
            INSERT INTO loan (equipment_id, borrower, date_from, date_to, status)
                VALUES (1, 'alice', '2999-01-01', '2999-01-05', 'active');
        """)
    assert "imported 2 equipment" in migrate.migrate("equipment", str(legacy))
    assert "imported 1 loan" in migrate.migrate("loans", str(legacy))
    assert "nothing to do" in migrate.migrate("loans", str(legacy))       # safe to run twice
    with pytest.raises(FileNotFoundError):
        migrate.migrate("loans", str(databases / "missing.db"))

    with TestClient(equipment_service.app) as eq, TestClient(loan_service.app) as lo:
        assert [e["name"] for e in eq.get("/equipment").json()] == ["Camera", "Tripod"]
        assert eq.delete("/equipment/1").status_code == 409                # booking_copy was imported
        assert lo.get("/loans").json()[0]["equipment_name"] == "Camera"    # equipment_copy was imported
        assert eq.post("/equipment", json={"name": "New"}).json()["id"] == 4   # ids are not reused
