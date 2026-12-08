import importlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).parent.parent


class Gateway:
    """Test stand-in for the nginx gateway: sends each request to the service that owns the URL.

    Tests call the same paths the frontend uses behind /api (e.g. /equipment, /loans/1).
    """

    def __init__(self, equipment, loans):
        self.routes = {"/equipment": equipment, "/loans": loans}

    def _client(self, path):
        return next(c for prefix, c in self.routes.items() if path.startswith(prefix))

    def __getattr__(self, method):  # get, post, patch, delete
        return lambda path, **kw: getattr(self._client(path), method)(path, **kw)


@pytest.fixture
def services(tmp_path, monkeypatch):
    monkeypatch.setenv("LENDING_DB", str(tmp_path / "test.db"))
    from app import common, db, equipment_service, loan_service
    for m in (db, common, equipment_service, loan_service):
        importlib.reload(m)
    with TestClient(equipment_service.app) as eq, TestClient(loan_service.app) as lo:
        yield eq, lo


@pytest.fixture
def client(services):
    return Gateway(*services)


def add(c, name="Drill"):
    return c.post("/equipment", json={"name": name, "description": "x"}).json()["id"]


def loan(c, eid, f, t):
    return c.post("/loans", json={"equipment_id": eid, "date_from": f, "date_to": t})


def test_equipment_crud(client):
    eid = add(client)
    assert client.get(f"/equipment/{eid}").json()["name"] == "Drill"
    assert client.patch(f"/equipment/{eid}", json={"name": "Hammer"}).json()["name"] == "Hammer"
    assert len(client.get("/equipment").json()) == 1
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


def test_data_persists_across_restart(client):
    add(client, "Projector")
    from app import equipment_service
    with TestClient(equipment_service.app) as c2:  # new app lifecycle, same DB file
        assert c2.get("/equipment").json()[0]["name"] == "Projector"


def test_services_share_one_database(services):
    eq, lo = services
    eid = eq.post("/equipment", json={"name": "Drill"}).json()["id"]
    assert lo.post("/loans", json={"equipment_id": eid, "date_from": "2030-06-01", "date_to": "2030-06-02"}).status_code == 201
    # the equipment service sees the loan written by the loan service
    assert eq.delete(f"/equipment/{eid}").status_code == 409
    assert eq.get("/equipment/search", params={"from": "2030-06-01", "to": "2030-06-01"}).json() == []


def test_each_service_identifies_itself(services):
    eq, lo = services
    assert eq.get("/health").json() == {"status": "ok", "service": "equipment-service"}
    assert lo.get("/loans").headers["X-Service"] == "loan-service"


def test_frontend_only_talks_to_the_gateway():
    html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    assert 'const API_BASE = "/api"' in html and "fetch(API_BASE + path" in html
    assert "localhost:8000" not in html and "-service" not in html   # knows nothing about the backend layout


def test_gateway_routes_every_resource():
    conf = (ROOT / "gateway" / "default.conf").read_text(encoding="utf-8")
    for needle in ("location /api/equipment", "location /api/loans", "equipment-service:8000",
                   "loan-service:8000", "frontend:8080"):
        assert needle in conf


@pytest.mark.parametrize("slug", ["equipment", "loans"])
def test_openapi_spec_files_are_current(services, slug):
    eq, lo = services
    live = (eq if slug == "equipment" else lo).get(f"/api/openapi/{slug}.json").json()
    spec = json.loads((ROOT / "documentation" / f"openapi-{slug}.json").read_text(encoding="utf-8"))
    assert spec == live, "run: python tools/export_openapi.py"
    assert spec["servers"] == [{"url": "/api", "description": "Gateway"}]


def test_cancel_frees_dates_and_cancelled_loan_is_locked(client):
    eid = add(client)
    lid = loan(client, eid, "2030-04-01", "2030-04-05").json()["id"]
    assert loan(client, eid, "2030-04-03", "2030-04-04").status_code == 409
    client.post(f"/loans/{lid}/cancel")
    assert loan(client, eid, "2030-04-03", "2030-04-04").status_code == 201   # dates are free again
    assert client.patch(f"/loans/{lid}", json={"borrower": "bob"}).status_code == 409   # cancelled
    assert len(client.get("/loans", params={"include_cancelled": True}).json()) == 2


def test_input_rules(client):
    eid = add(client)
    lid = loan(client, eid, "2030-05-01", "2030-05-05").json()["id"]
    assert client.post("/equipment", json={"name": ""}).status_code == 422          # name required
    assert client.patch(f"/loans/{lid}", json={"date_to": "2030-04-30"}).status_code == 422   # end before start
    r = client.get("/equipment/search", params={"from": "2030-05-10", "to": "2030-05-01"})
    assert r.status_code == 422
    r = client.get("/loans/999")
    assert r.status_code == 404 and r.json() == {"detail": "Loan 999 not found"}
