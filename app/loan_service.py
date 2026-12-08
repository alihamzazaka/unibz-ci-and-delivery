"""Loan service: loans of an item for a date range, and the no-overlap rule.

Container: loan-service. Gateway routes /api/loans/* here.
Own database: loans.db. Publishes loan.created/changed/cancelled/deleted.
Needs to know which equipment exists (and its name): it keeps equipment_copy,
filled from the equipment-service's equipment.* events - no call to that service.
"""
from datetime import date
from typing import Optional

from fastapi import HTTPException, Path, Query
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import db
from .common import E422, create_app, err
from .messaging import publish


class LoanIn(BaseModel):
    equipment_id: int = Field(examples=[1])
    borrower: str = Field("", examples=["alice"])
    date_from: date = Field(description="First day of the loan (inclusive), YYYY-MM-DD", examples=["2027-01-10"])
    date_to: date = Field(description="Last day of the loan (inclusive), YYYY-MM-DD", examples=["2027-01-15"])

    @model_validator(mode="after")
    def check_range(self):
        if self.date_to < self.date_from:
            raise ValueError("date_to must be on or after date_from")
        return self


class LoanPatch(BaseModel):
    """Only the fields that are sent are changed; the new range must not overlap another active loan."""
    model_config = ConfigDict(json_schema_extra={"examples": [{"date_to": "2027-01-12"}]})
    borrower: Optional[str] = None
    date_from: Optional[date] = None
    date_to: Optional[date] = None


class Loan(LoanIn):
    model_config = ConfigDict(json_schema_extra={"examples": [{
        "id": 1, "equipment_id": 1, "borrower": "alice",
        "date_from": "2027-01-10", "date_to": "2027-01-15", "status": "active",
        "equipment_name": "Canon EOS R6"}]})
    id: int
    status: str = Field(description="`active` or `cancelled`", examples=["active"])
    equipment_name: Optional[str] = Field(
        None, description="From the loan-service's own copy of the equipment (kept up to date by events)",
        examples=["Canon EOS R6"])


SCHEMA = """
CREATE TABLE IF NOT EXISTS loan (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    equipment_id INTEGER NOT NULL,
    borrower     TEXT NOT NULL DEFAULT '',
    date_from    TEXT NOT NULL,
    date_to      TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'cancelled')),
    version      INTEGER NOT NULL DEFAULT 1
);
-- copy of the equipment-service's items (only what this service needs), updated by equipment.* events
CREATE TABLE IF NOT EXISTS equipment_copy (
    id      INTEGER PRIMARY KEY,
    name    TEXT NOT NULL,
    deleted INTEGER NOT NULL DEFAULT 0,
    version INTEGER NOT NULL
);
"""
store = db.Database("loans.db", SCHEMA)
SUBSCRIBES = ["equipment.*"]


def _event(conn, kind: str, row, status: str | None = None, version: int | None = None) -> None:
    loan = {k: row[k] for k in ("id", "equipment_id", "borrower", "date_from", "date_to", "status", "version")}
    publish(conn, f"loan.{kind}", {**loan, "status": status or loan["status"], "version": version or loan["version"]})


def handle_event(routing_key: str, item: dict) -> None:
    """Keep equipment_copy up to date. Idempotent: an event older than (or equal to) what we have is ignored.

    When an item is removed, its loan history is removed too (as before the split), and a
    loan.deleted event is published for each loan so the equipment-service's copy follows.
    """
    with store.transaction() as conn:
        applied = conn.execute(
            """INSERT INTO equipment_copy (id, name, deleted, version) VALUES (:id, :name, :deleted, :version)
               ON CONFLICT (id) DO UPDATE SET name = excluded.name, deleted = excluded.deleted,
                 version = excluded.version
               WHERE excluded.version > equipment_copy.version""", item).rowcount
        if applied and item["deleted"]:
            for row in conn.execute("SELECT * FROM loan WHERE equipment_id = ?", (item["id"],)).fetchall():
                conn.execute("DELETE FROM loan WHERE id = ?", (row["id"],))
                _event(conn, "deleted", row, status="deleted", version=row["version"] + 1)


E404_EQ = err(404, "No equipment with this id", "Equipment 7 not found")
E404_LOAN = err(404, "No loan with this id", "Loan 7 not found")
E409_OVERLAP = err(409, "Overlaps another active loan of the same equipment",
                   "Equipment 1 is already loaned in that period (loan 3)")
LID = Path(description="Loan id", examples=[1])

app = create_app(
    name="loan-service",
    slug="loans",
    title="Equipment Lending - Loan service",
    description="Create, change and cancel loans. Overlapping active loans for the same item are rejected (409).",
    tags=[{"name": "loans", "description": "Loans of an item for a date range"}],
    database=store,
    subscribes=SUBSCRIBES,
    handle=handle_event,
)

SELECT_LOAN = """SELECT l.*, c.name AS equipment_name FROM loan l
                 LEFT JOIN equipment_copy c ON c.id = l.equipment_id"""


def _equipment_exists_or_404(conn, eid: int):
    # local copy: works even when the equipment-service is down
    if not conn.execute("SELECT 1 FROM equipment_copy WHERE id = ? AND NOT deleted", (eid,)).fetchone():
        raise HTTPException(404, f"Equipment {eid} not found")


def _loan_or_404(conn, lid: int):
    row = conn.execute(SELECT_LOAN + " WHERE l.id = ?", (lid,)).fetchone()
    if not row:
        raise HTTPException(404, f"Loan {lid} not found")
    return row


def _check_no_overlap(conn, equipment_id: int, d_from: date, d_to: date, ignore_loan: int | None = None):
    """Business rule: an item cannot be on two active loans whose (inclusive) date ranges intersect."""
    clash = conn.execute(
        """SELECT id FROM loan
           WHERE equipment_id = ? AND status = 'active' AND id IS NOT ?
             AND date_from <= ? AND ? <= date_to""",
        (equipment_id, ignore_loan, d_to.isoformat(), d_from.isoformat()),
    ).fetchone()
    if clash:
        raise HTTPException(409, f"Equipment {equipment_id} is already loaned in that period (loan {clash['id']})")


def _loan(row) -> Loan:
    return Loan(**dict(row))


@app.get("/loans", response_model=list[Loan], tags=["loans"], summary="List loans")
def list_loans(include_cancelled: bool = Query(False, description="Also return cancelled loans")):
    sql = SELECT_LOAN + ("" if include_cancelled else " WHERE l.status = 'active'") + " ORDER BY l.id"
    with store.connect() as conn:
        return [_loan(r) for r in conn.execute(sql)]


@app.get("/loans/{lid}", response_model=Loan, tags=["loans"], summary="Get one loan", responses={**E404_LOAN})
def get_loan(lid: int = LID):
    with store.connect() as conn:
        return _loan(_loan_or_404(conn, lid))


@app.post("/loans", response_model=Loan, status_code=201, tags=["loans"], summary="Create a loan",
          responses={**E404_EQ, **E409_OVERLAP, **E422})
def create_loan(body: LoanIn):
    with store.transaction() as conn:
        _equipment_exists_or_404(conn, body.equipment_id)
        _check_no_overlap(conn, body.equipment_id, body.date_from, body.date_to)
        cur = conn.execute(
            "INSERT INTO loan (equipment_id, borrower, date_from, date_to) VALUES (?, ?, ?, ?)",
            (body.equipment_id, body.borrower, body.date_from.isoformat(), body.date_to.isoformat()))
        row = _loan_or_404(conn, cur.lastrowid)
        _event(conn, "created", row)
    return _loan(row)


@app.patch("/loans/{lid}", response_model=Loan, tags=["loans"], summary="Change a loan",
           responses={**E404_LOAN, **err(409, "New dates overlap another active loan, or the loan is cancelled",
                                         "Loan 2 is cancelled"), **E422})
def change_loan(body: LoanPatch, lid: int = LID):
    with store.transaction() as conn:
        cur = dict(_loan_or_404(conn, lid))
        if cur["status"] != "active":
            raise HTTPException(409, f"Loan {lid} is cancelled")
        upd = body.model_dump(exclude_none=True)
        d_from = upd.get("date_from", date.fromisoformat(cur["date_from"]))
        d_to = upd.get("date_to", date.fromisoformat(cur["date_to"]))
        if d_to < d_from:
            raise HTTPException(422, "date_to must be on or after date_from")
        _check_no_overlap(conn, cur["equipment_id"], d_from, d_to, ignore_loan=lid)
        conn.execute("UPDATE loan SET borrower = ?, date_from = ?, date_to = ?, version = version + 1 WHERE id = ?",
                     (upd.get("borrower", cur["borrower"]), d_from.isoformat(), d_to.isoformat(), lid))
        row = _loan_or_404(conn, lid)
        _event(conn, "changed", row)
    return _loan(row)


@app.post("/loans/{lid}/cancel", response_model=Loan, tags=["loans"], summary="Cancel a loan",
          description="Marks the loan as cancelled (kept as history) and frees its dates.",
          responses={**E404_LOAN})
def cancel_loan(lid: int = LID):
    with store.transaction() as conn:
        if _loan_or_404(conn, lid)["status"] == "active":
            conn.execute("UPDATE loan SET status = 'cancelled', version = version + 1 WHERE id = ?", (lid,))
            _event(conn, "cancelled", _loan_or_404(conn, lid))
        row = _loan_or_404(conn, lid)
    return _loan(row)
