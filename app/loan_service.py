"""Loan service: loans of an item for a date range, and the no-overlap rule.

Container: loan-service. Gateway routes /api/loans/* here.
Shared-database stage: checking that the equipment exists still reads the
equipment table directly from the shared database.
"""
from datetime import date
from typing import Optional

from fastapi import HTTPException, Path, Query
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import db
from .common import E422, create_app, err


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
        "date_from": "2027-01-10", "date_to": "2027-01-15", "status": "active"}]})
    id: int
    status: str = Field(description="`active` or `cancelled`", examples=["active"])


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
)


def _equipment_exists_or_404(conn, eid: int):
    if not conn.execute("SELECT 1 FROM equipment WHERE id = ?", (eid,)).fetchone():
        raise HTTPException(404, f"Equipment {eid} not found")


def _loan_or_404(conn, lid: int):
    row = conn.execute("SELECT * FROM loan WHERE id = ?", (lid,)).fetchone()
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
    sql = "SELECT * FROM loan" + ("" if include_cancelled else " WHERE status = 'active'") + " ORDER BY id"
    with db.connect() as conn:
        return [_loan(r) for r in conn.execute(sql)]


@app.get("/loans/{lid}", response_model=Loan, tags=["loans"], summary="Get one loan", responses={**E404_LOAN})
def get_loan(lid: int = LID):
    with db.connect() as conn:
        return _loan(_loan_or_404(conn, lid))


@app.post("/loans", response_model=Loan, status_code=201, tags=["loans"], summary="Create a loan",
          responses={**E404_EQ, **E409_OVERLAP, **E422})
def create_loan(body: LoanIn):
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            _equipment_exists_or_404(conn, body.equipment_id)
            _check_no_overlap(conn, body.equipment_id, body.date_from, body.date_to)
            cur = conn.execute(
                "INSERT INTO loan (equipment_id, borrower, date_from, date_to) VALUES (?, ?, ?, ?)",
                (body.equipment_id, body.borrower, body.date_from.isoformat(), body.date_to.isoformat()))
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        return _loan(_loan_or_404(conn, cur.lastrowid))


@app.patch("/loans/{lid}", response_model=Loan, tags=["loans"], summary="Change a loan",
           responses={**E404_LOAN, **err(409, "New dates overlap another active loan, or the loan is cancelled",
                                         "Loan 2 is cancelled"), **E422})
def change_loan(body: LoanPatch, lid: int = LID):
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            cur = dict(_loan_or_404(conn, lid))
            if cur["status"] != "active":
                raise HTTPException(409, f"Loan {lid} is cancelled")
            upd = body.model_dump(exclude_none=True)
            d_from = upd.get("date_from", date.fromisoformat(cur["date_from"]))
            d_to = upd.get("date_to", date.fromisoformat(cur["date_to"]))
            if d_to < d_from:
                raise HTTPException(422, "date_to must be on or after date_from")
            _check_no_overlap(conn, cur["equipment_id"], d_from, d_to, ignore_loan=lid)
            conn.execute("UPDATE loan SET borrower = ?, date_from = ?, date_to = ? WHERE id = ?",
                         (upd.get("borrower", cur["borrower"]), d_from.isoformat(), d_to.isoformat(), lid))
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        return _loan(_loan_or_404(conn, lid))


@app.post("/loans/{lid}/cancel", response_model=Loan, tags=["loans"], summary="Cancel a loan",
          description="Marks the loan as cancelled (kept as history) and frees its dates.",
          responses={**E404_LOAN})
def cancel_loan(lid: int = LID):
    with db.connect() as conn:
        _loan_or_404(conn, lid)
        conn.execute("UPDATE loan SET status = 'cancelled' WHERE id = ?", (lid,))
        return _loan(_loan_or_404(conn, lid))
