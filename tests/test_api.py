import importlib

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("LENDING_DB", str(tmp_path / "test.db"))
    from app import db, main
    importlib.reload(db); importlib.reload(main)
    with TestClient(main.app) as c:
        yield c


def add(c, name="Drill"):
    return c.post("/equipment", json={"name": name, "description": "x"}).json()["id"]


def loan(c, eid, f, t):
    return c.post("/loans", json={"equipment_id": eid, "date_from": f, "date_to": t})


def test_equipment_crud(client):
    eid = add(client)
    assert client.get(f"/equipment/{eid}").json()["name"] == "Drill"
    assert client.patch(f"/equipment/{eid}", json={"name": "Hammer"}).json()["name"] == "Hammer"
    assert len(client.get("/equipment").json()) == 2  # deliberately wrong: CI failure demo
    assert client.delete(f"/equipment/{eid}").status_code == 204
    assert client.get(f"/equipment/{eid}").status_code == 404


def test_overlap_rejected_and_adjacent_allowed(client):
    eid = add(client)
    assert loan(client, eid, "2030-01-10", "2030-01-15").status_code == 201
    assert loan(client, eid, "2030-01-15", "2030-01-20").status_code == 409   # shares the 15th
    assert loan(client, eid, "2030-01-01", "2030-01-31").status_code == 409   # encloses
    assert loan(client, eid, "2030-01-16", "2030-01-20").status_code == 201   # next day is fine


def test_change_and_cancel(client):
    eid = add(client)
    a = loan(client, eid, "2030-02-01", "2030-02-05").json()["id"]
    b = loan(client, eid, "2030-02-10", "2030-02-12").json()["id"]
    assert client.patch(f"/loans/{b}", json={"date_from": "2030-02-04"}).status_code == 409
    assert client.patch(f"/loans/{a}", json={"date_to": "2030-02-06"}).status_code == 200  # own range ignored
    assert client.post(f"/loans/{a}/cancel").json()["status"] == "cancelled"
    assert client.patch(f"/loans/{b}", json={"date_from": "2030-02-04"}).status_code == 200
    assert [l["id"] for l in client.get("/loans").json()] == [b]


def test_search_available(client):
    e1, e2 = add(client, "Camera"), add(client, "Tripod")
    loan(client, e1, "2030-03-01", "2030-03-10")
    ids = [e["id"] for e in client.get("/equipment/search", params={"from": "2030-03-05", "to": "2030-03-06"}).json()]
    assert ids == [e2]
    ids = [e["id"] for e in client.get("/equipment/search", params={"from": "2030-03-11", "to": "2030-03-12"}).json()]
    assert ids == [e1, e2]


def test_validation(client):
    eid = add(client)
    assert loan(client, eid, "2030-01-10", "2030-01-01").status_code == 422
    assert loan(client, 999, "2030-01-01", "2030-01-02").status_code == 404
    loan(client, eid, "2999-01-01", "2999-01-02")
    assert client.delete(f"/equipment/{eid}").status_code == 409  # has upcoming loan


def test_data_persists_across_restart(client, tmp_path):
    add(client, "Projector")
    from app import main
    with TestClient(main.app) as c2:  # new app lifecycle, same DB file
        assert c2.get("/equipment").json()[0]["name"] == "Projector"


def test_web_ui_is_served(client):
    r = client.get("/", follow_redirects=True)
    assert r.status_code == 200 and "Equipment" in r.text and "text/html" in r.headers["content-type"]
